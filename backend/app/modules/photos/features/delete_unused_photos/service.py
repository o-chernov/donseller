import logging
import uuid
from collections.abc import Sequence
from datetime import datetime, timedelta

from sqlalchemy import ColumnElement, exists, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import InstrumentedAttribute

from app.core.database import worker_session
from app.core.file_storage import FileStorageError, get_file_storage
from app.modules.photos.domain.photo import Photo, PhotoSize, photo_file_key

# Уборка фото, которые никому не нужны: форму не сохранили, фото убрали
# с карточки, товар или аккаунт удалили. Запускается по расписанию и сама
# смотрит, что используется: каскадное удаление в базе событий не создаёт,
# а расписание ничего не пропустит

logger = logging.getLogger(__name__)

# Сколько хранить фото, которое нигде не стоит: продавец мог убрать его
# по ошибке или вернуться к форме через несколько дней
UNUSED_PHOTO_LIFETIME = timedelta(days=14)
# Сколько фото стереть за один запуск. Воркер один, и письма ждать не должны
DELETION_BATCH_SIZE = 100


# usages — колонки, в которых хранятся ссылки на фото. Где фото используются,
# модуль photos не знает: список собирает точка сборки (worker.py).
# Возвращает, сколько фото стёрто
async def delete_unused_photos(
    usages: Sequence[InstrumentedAttribute[uuid.UUID] | InstrumentedAttribute[uuid.UUID | None]],
    now: datetime,
) -> int:
    async with worker_session() as session:
        await _mark_usage(session, or_(*(exists().where(usage == Photo.id) for usage in usages)), now)

        # Список — сразу, а не «следующее фото» в цикле: фото, которое
        # удалить не вышло, нашлось бы снова и снова
        photo_ids = list(
            await session.scalars(
                select(Photo.id)
                .where(Photo.unused_since < now - UNUSED_PHOTO_LIFETIME)
                .order_by(Photo.unused_since)
                .limit(DELETION_BATCH_SIZE)
            )
        )
        await session.commit()

        deleted_count = 0
        for photo_id in photo_ids:
            try:
                deleted_count += await _delete_photo(session, photo_id)
            except IntegrityError:
                # Фото прикрепили после проверки — база не дала его удалить
                await session.rollback()
            except FileStorageError:
                # Хранилище не отвечает: запись осталась, остальное —
                # при следующем запуске
                await session.rollback()
                logger.warning("Уборка фото остановлена: хранилище не отвечает", exc_info=True)
                break
    return deleted_count


# Отметить, что с какого момента не используется, и снять отметку с того,
# что снова прикрепили
async def _mark_usage(session: AsyncSession, is_used: ColumnElement[bool], now: datetime) -> None:
    await session.execute(
        update(Photo).where(Photo.unused_since.is_not(None), is_used).values(unused_since=None)
    )
    await session.execute(
        update(Photo).where(Photo.unused_since.is_(None), ~is_used).values(unused_since=now)
    )
    await session.commit()


# Стереть одно фото в своей транзакции: сначала запись (внешний ключ не даст
# удалить нужное), потом файлы, и только затем commit. Оборвётся посередине —
# запись останется, и всё повторится: удалять файл можно сколько угодно раз.
# Занятую строку пропускаем: фото как раз прикрепляют к товару
async def _delete_photo(session: AsyncSession, photo_id: uuid.UUID) -> bool:
    photo = await session.get(Photo, photo_id, with_for_update={"skip_locked": True})
    if photo is None:
        await session.rollback()
        return False
    await session.delete(photo)
    await session.flush()
    storage = get_file_storage()
    for size in PhotoSize:
        storage.delete(photo_file_key(photo_id, size))
    await session.commit()
    return True
