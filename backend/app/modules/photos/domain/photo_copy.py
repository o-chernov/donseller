"""Выбор источника по id после проверки прав вызывающим сервисом."""

import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field

from sqlalchemy import and_, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.file_storage import FileStorageError
from app.modules.photos.domain.photo import (
    Photo,
    PhotoFileSource,
    PhotoSize,
    photo_file_key,
    published_photo_key,
    usable_photo_condition,
)
from app.modules.photos.domain.temporary_photo_file import TemporaryPhotoFile


@dataclass(frozen=True)
class PhotoCopy:
    """Временные байты либо ключ для чтения после завершения транзакции."""

    file_key: str | None = None
    content: bytes | None = field(default=None, repr=False)

    def read(self, read_file: Callable[[str, int], bytes], max_bytes: int) -> bytes:
        """Отсутствующую временную копию нельзя подменять файлом с таким же ключом."""
        if self.file_key is not None:
            return read_file(self.file_key, max_bytes)
        if not self.content or len(self.content) > max_bytes:
            raise FileStorageError("Копия фотографии недоступна")
        return self.content


async def find_photo_copies(
    session: AsyncSession, photo_ids: Sequence[uuid.UUID], size: PhotoSize, max_bytes: int,
) -> tuple[PhotoCopy, ...]:
    """Одним запросом получить источник и нужный размер в порядке продавца.

    У старого фото источник пуст. При отсутствии самой строки Photo, потере
    временной копии или превышении лимита вернуть недоступную копию без ключа.
    """
    if not photo_ids:
        return ()
    rows = await session.execute(
        select(Photo.id, Photo.file_source, TemporaryPhotoFile.content)
        .outerjoin(TemporaryPhotoFile, and_(
            Photo.file_source == PhotoFileSource.TEMPORARY,
            TemporaryPhotoFile.photo_id == Photo.id,
            TemporaryPhotoFile.size == size,
            func.octet_length(TemporaryPhotoFile.content) <= max_bytes,
        ))
        .where(Photo.id.in_(photo_ids), usable_photo_condition())
    )
    copies = {
        photo_id: (
            PhotoCopy(content=content) if source == PhotoFileSource.TEMPORARY
            else PhotoCopy(file_key=(
                published_photo_key(photo_id, size) if source == PhotoFileSource.PUBLISHED
                else photo_file_key(photo_id, size)
            ))
        )
        for photo_id, source, content in rows
    }
    return tuple(copies.get(photo_id) or PhotoCopy() for photo_id in photo_ids)
