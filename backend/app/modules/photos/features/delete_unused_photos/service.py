import asyncio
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
from app.modules.photos.domain.photo import Photo, PhotoFileSource, PhotoSize, photo_file_key, published_photo_key

# Уборка фото, которые никому не нужны: форму не сохранили, фото убрали
# с карточки, товар или аккаунт удалили. Запускается по расписанию и сама
# смотрит, что используется: каскадное удаление в базе событий не создаёт,
# а расписание ничего не пропустит

logger = logging.getLogger(__name__)

# Сколько хранить фото, которое нигде не стоит: продавец мог убрать его
# по ошибке или вернуться к форме через несколько дней
UNUSED_PHOTO_LIFETIME = timedelta(days=14)
UNUSED_TEMPORARY_LIFETIME = timedelta(hours=24)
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
        used = or_(*(exists().where(usage == Photo.id) for usage in usages))
        await _mark_usage(session, used, now)
        expired = or_(
            Photo.unused_since < now - UNUSED_PHOTO_LIFETIME,
            (Photo.file_source == PhotoFileSource.TEMPORARY)
            & (Photo.unused_since < now - UNUSED_TEMPORARY_LIFETIME),
        )

        # Список — сразу, а не «следующее фото» в цикле: фото, которое
        # удалить не вышло, нашлось бы снова и снова
        photo_ids = list(
            await session.scalars(
                select(Photo.id)
                .where(expired)
                .order_by(Photo.unused_since)
                .limit(DELETION_BATCH_SIZE)
            )
        )
        await session.commit()

        deleted_count = 0
        for photo_id in photo_ids:
            try:
                photo = await _lock_unused_photo(session, photo_id, expired & ~used)
                if photo is None:
                    await session.rollback()
                    continue
                if photo.file_source != PhotoFileSource.TEMPORARY or photo.withdrawn_at is not None:
                    # Изъятие уже запрещает новые связи. Сохраняем источник,
                    # чтобы не изменить срок уборки временной копии при повторе.
                    if photo.withdrawn_at is None:
                        photo.file_source = PhotoFileSource.DELETING
                    await session.commit()
                    await asyncio.to_thread(_delete_files, photo_id, withdrawn=photo.withdrawn_at is not None)
                    photo = await _lock_unused_photo(session, photo_id, expired & ~used)
                    if photo is None:
                        await session.rollback()
                        continue
                # Последняя защита от поздней записи перед потерей id.
                # Обычный черновик хранится только в БД, его удаляет FK.
                await session.delete(photo)
                await session.commit()
                deleted_count += 1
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


def _delete_files(photo_id: uuid.UUID, *, withdrawn: bool) -> None:
    storage = get_file_storage()
    remove = storage.delete_and_verify if withdrawn else storage.delete
    for size in PhotoSize:
        # При сбое сохраняется отметка изъятия или удаления. Оба пути
        # идемпотентны, включая прежний закрытый экземпляр после переноса.
        remove(published_photo_key(photo_id, size))
        remove(photo_file_key(photo_id, size))


async def _lock_unused_photo(
    session: AsyncSession, photo_id: uuid.UUID, removable: ColumnElement[bool],
) -> Photo | None:
    """Занятую строку пропустить. После блокировки заново проверить срок и все связи."""
    lock = {"skip_locked": True}
    photo = await session.get(Photo, photo_id, with_for_update=lock, populate_existing=True)
    if photo is None or not await session.scalar(select(Photo.id).where(Photo.id == photo_id, removable)):
        return None
    return photo
