"""Поэтапный перенос прежних снимков при остановленной записи в старую область."""

import asyncio
import uuid
from datetime import UTC, datetime
from enum import StrEnum

from sqlalchemy import select

from app.core.database import worker_session
from app.core.file_storage import FileStorage, FileStorageError
from app.core.images import ImageUnreadable, fitted_size, verify_webp_copy
from app.core.settings import settings
from app.modules.catalog.domain.photo_access import has_approved_placement
from app.modules.catalog.domain.photo_publication import PhotoPublication, request_publication
from app.modules.photos.domain.errors import PhotosTemporarilyUnavailable
from app.modules.photos.domain.photo import (
    MAX_COPY_BYTES,
    PHOTO_MAX_SIDES,
    Photo,
    PhotoFileSource,
    PhotoSize,
    photo_file_key,
    published_photo_key,
)
from app.modules.photos.domain.temporary_photo_file import TemporaryPhotoFile, require_temporary_space


class TransferAction(StrEnum):
    AUDIT = "audit"
    STAGE = "stage"
    VERIFY = "verify"


class TransferResult(StrEnum):
    PRIVATE = "private"
    APPROVED = "approved"
    VERIFIED = "verified"
    BLOCKED = "blocked"
    BUSY = "busy"
    INVALID = "invalid"
    NO_SPACE = "no_space"
    CHANGED = "changed"
    MISMATCH = "mismatch"


def _read_originals(storage: FileStorage, photo: Photo) -> dict[PhotoSize, bytes]:
    """Размеры получены от большой копии, как в загрузчике. Исходный JPEG не нужен."""
    if min(photo.width, photo.height) <= 0 or max(photo.width, photo.height) > PHOTO_MAX_SIDES[PhotoSize.LARGE]:
        raise ImageUnreadable
    copies = {}
    for size in PhotoSize:
        content = storage.read(photo_file_key(photo.id, size), MAX_COPY_BYTES)
        verify_webp_copy(content, fitted_size(photo.width, photo.height, PHOTO_MAX_SIDES[size]))
        copies[size] = content
    return copies


async def prepare_photo_storage(
    storage: FileStorage, photo_id: uuid.UUID, action: TransferAction,
) -> TransferResult:
    """Обработать один id без смены прав и без удаления прежних файлов.

    Только stage записывает данные. Временный комплект, источник и задание
    фиксируются атомарно. Реальную публикацию выполняет штатный подписчик.
    Verify сравнивает каждый размер с сохранённым оригиналом после доставки.
    """
    async with worker_session() as session:
        photo = await session.get(Photo, photo_id)
        if photo is None or photo.withdrawn_at or photo.file_source == PhotoFileSource.DELETING:
            return TransferResult.BLOCKED
        if await session.get(PhotoPublication, photo_id):
            return TransferResult.BUSY
        legacy = photo.file_source in (None, PhotoFileSource.STORAGE)
        if action == TransferAction.VERIFY:
            if legacy:
                return TransferResult.BLOCKED
        elif not legacy or (action == TransferAction.STAGE and settings.PUBLIC_MEDIA_URL):
            return TransferResult.BLOCKED

        snapshot = (photo.uploaded_by, photo.width, photo.height, photo.file_source)
        await session.commit()
        try:
            copies = await asyncio.to_thread(_read_originals, storage, photo)
            if action == TransferAction.VERIFY and photo.file_source == PhotoFileSource.PUBLISHED:
                for size, original in copies.items():
                    key = published_photo_key(photo_id, size)
                    if await asyncio.to_thread(storage.read, key, MAX_COPY_BYTES) != original:
                        return TransferResult.MISMATCH
        except (FileStorageError, ImageUnreadable):
            return TransferResult.INVALID

        photo = await session.get(
            Photo, photo_id, populate_existing=True, with_for_update=action == TransferAction.STAGE,
        )
        if (
            photo is None or photo.withdrawn_at
            or snapshot != (photo.uploaded_by, photo.width, photo.height, photo.file_source)
            or await session.get(PhotoPublication, photo_id)
        ):
            return TransferResult.CHANGED
        if action == TransferAction.VERIFY:
            if photo.file_source == PhotoFileSource.TEMPORARY:
                rows = await session.execute(
                    select(TemporaryPhotoFile.size, TemporaryPhotoFile.content)
                    .where(TemporaryPhotoFile.photo_id == photo_id)
                )
                if dict(rows.all()) != copies:
                    return TransferResult.MISMATCH
            return TransferResult.VERIFIED

        approved = photo.uploaded_by is not None and await has_approved_placement(
            session, photo_id, photo.uploaded_by
        )
        if action == TransferAction.STAGE:
            try:
                await require_temporary_space(
                    session, sum(map(len, copies.values())), settings.TEMPORARY_PHOTO_LIMIT_MIB * 1024 * 1024,
                )
            except PhotosTemporarilyUnavailable:
                return TransferResult.NO_SPACE
            photo.file_source = PhotoFileSource.TEMPORARY
            session.add_all(
                TemporaryPhotoFile(photo_id=photo_id, size=size, content=content)
                for size, content in copies.items()
            )
            if approved:
                await request_publication(session, photo_id, datetime.now(UTC))
            await session.commit()
        return TransferResult.APPROVED if approved else TransferResult.PRIVATE
