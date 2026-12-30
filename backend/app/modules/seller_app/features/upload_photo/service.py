import asyncio
import uuid
from collections.abc import Awaitable, Callable
from datetime import datetime

from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.images import ImageProcessingBusy, image_processing_slot
from app.core.rate_limit import InMemoryRateLimiter
from app.core.settings import settings
from app.modules.auth.domain.user import User
from app.modules.photos.domain.errors import (
    PhotosTemporarilyUnavailable,
    PhotoUploadLimitReached,
)
from app.modules.photos.domain.photo import PhotoView, photo_view
from app.modules.photos.domain.photo_intake import add_photo, prepare_photo
from app.modules.seller_app.domain.errors import EmailNotConfirmed

# Загрузить фото: оно уходит на сервер сразу после выбора, до сохранения формы.
# В ответ — id и адреса; к товару или точке фото прикрепит сохранение формы.
# Не сохранили форму — фото сотрёт уборка (photos/features/delete_unused_photos)

# Честному продавцу столько не загрузить: это 200 товаров по 5 фото в день.
# Предел — от скрипта, который забил бы хранилище
PHOTO_UPLOADS_PER_SELLER = InMemoryRateLimiter(max_attempts=1000, window_seconds=24 * 60 * 60)

# Сколько читать файл. На сервере он уже целиком принят nginx и читается
# мгновенно; без предела медленный отправитель держал бы место в очереди
FILE_READ_TIMEOUT_SECONDS = 30
FILE_WRITE_TIMEOUT_SECONDS = 15


# read_file отдаёт содержимое файла. Сервис зовёт её сам, когда дождался места
# в очереди на обработку: ждущие загрузки не держат свои файлы в памяти.
# Откуда файл — из формы, от бота, — сервис не знает
async def upload_photo(
    session: AsyncSession,
    seller_id: uuid.UUID,
    read_file: Callable[[], Awaitable[bytes]],
    now: datetime,
) -> PhotoView:
    retry_after_seconds = PHOTO_UPLOADS_PER_SELLER.hit(str(seller_id))
    if retry_after_seconds is not None:
        raise PhotoUploadLimitReached(retry_after_seconds=retry_after_seconds)
    seller = await session.get(User, seller_id)
    if seller is None:
        raise LookupError("продавец не найден")
    if not seller.is_email_verified:
        raise EmailNotConfirmed()
    # Отпустить подключение к базе: дальше — очередь, процессор и сеть. Иначе
    # десяток загрузок занял бы все подключения, и сайт ждал бы вместе с ними
    await session.commit()
    if settings.TEMPORARY_PHOTO_LIMIT_MIB == 0:
        raise PhotosTemporarilyUnavailable()

    try:
        async with image_processing_slot():
            async with asyncio.timeout(FILE_READ_TIMEOUT_SECONDS):
                content = await read_file()
            prepared = await prepare_photo(content)
            async with asyncio.timeout(FILE_WRITE_TIMEOUT_SECONDS):
                photo = await add_photo(
                    session, seller_id, prepared, now,
                    temporary_limit=settings.TEMPORARY_PHOTO_LIMIT_MIB * 1024 * 1024,
                )
                await session.commit()
    except PhotosTemporarilyUnavailable:
        await session.rollback()
        raise
    except (ImageProcessingBusy, TimeoutError, DBAPIError):
        await session.rollback()
        # Сообщение драйвера может содержать значения из строки с байтами.
        raise PhotosTemporarilyUnavailable() from None
    return photo_view(photo)
