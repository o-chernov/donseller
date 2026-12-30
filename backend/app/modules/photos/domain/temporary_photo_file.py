"""Подготовленные WebP живут вместе с Photo, но не загружаются с карточками."""

import uuid

from sqlalchemy import ForeignKey, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base
from app.modules.photos.domain.errors import PhotosTemporarilyUnavailable
from app.modules.photos.domain.photo import PhotoSize


class TemporaryPhotoFile(Base):
    """По одной копии каждого размера. Удаление фото освобождает все его байты."""

    __tablename__ = "temporary_photo_files"

    photo_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("photos.id", ondelete="CASCADE"), primary_key=True
    )
    size: Mapped[PhotoSize] = mapped_column(primary_key=True)
    content: Mapped[bytes]


async def require_temporary_space(session: AsyncSession, incoming: int, limit: int) -> None:
    """Сверить объём WebP в байтах перед записью. Освобождение места видно после commit.

    Один замок PostgreSQL на короткую транзакцию записи для всех процессов.
    Сумму считает БД, без передачи файлов и отдельного счётчика для уборки.
    """
    if incoming > limit:
        raise PhotosTemporarilyUnavailable()
    await session.execute(select(func.pg_advisory_xact_lock(func.hashtext("photos.temporary_upload"))))
    used = await session.scalar(select(func.sum(func.octet_length(TemporaryPhotoFile.content))))
    if (used or 0) + incoming > limit:
        raise PhotosTemporarilyUnavailable()
