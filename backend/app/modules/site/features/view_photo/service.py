"""Проверка прав до обращения к файловому хранилищу. Ключ задаёт только сервер."""

import asyncio
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.file_storage import direct_file_url, get_file_storage
from app.modules.auth.domain.user import User, UserRole, is_user_blocked
from app.modules.catalog.domain.photo_access import is_photo_awaiting_moderation, is_public_photo
from app.modules.photos.domain.photo import MAX_COPY_BYTES, Photo, PhotoSize
from app.modules.photos.domain.photo_copy import PhotoCopy, find_photo_copies

# Большая копия ограничена 1600 × 1600. Ограничиваем и объём памяти на чтение
# из хранилища, и количество параллельных чтений на процесс.
# Отмена ожидания в asyncio не останавливает синхронное чтение. Отдельный пул
# ограничивает и те потоки, для которых браузер уже закрыл соединение.
_readers = ThreadPoolExecutor(max_workers=8, thread_name_prefix="photo")


async def _find_copy(session: AsyncSession, photo_id: uuid.UUID, size: PhotoSize) -> PhotoCopy:
    copy, = await find_photo_copies(session, [photo_id], size, MAX_COPY_BYTES)
    return copy


async def _read_copy(copy: PhotoCopy) -> bytes | str | None:
    """Старые адреса открывают готовые копии без проксирования байтов."""
    if copy.file_key is None:
        return copy.content
    if url := direct_file_url(copy.file_key):
        return url
    async with asyncio.timeout(15):
        return await asyncio.get_running_loop().run_in_executor(
            _readers, get_file_storage().read, copy.file_key, MAX_COPY_BYTES,
        )


async def view_public_photo(
    session: AsyncSession, photo_id: uuid.UUID, size: PhotoSize, now: datetime,
) -> bytes | str | None:
    """Публичный просмотр никогда не использует сессию продавца или администратора."""
    allowed = await is_public_photo(session, photo_id, now)
    copy = await _find_copy(session, photo_id, size) if allowed else None
    await session.commit()
    return await _read_copy(copy) if copy else None


async def view_private_photo(
    session: AsyncSession, photo_id: uuid.UUID, size: PhotoSize, user: User | None,
) -> bytes | str | None:
    """Продавец открывает собственный файл, администратор — материал из очереди."""
    allowed = False
    if user is not None and not is_user_blocked(user):
        if user.role == UserRole.SELLER:
            allowed = await session.scalar(select(Photo.uploaded_by).where(Photo.id == photo_id)) == user.id
        elif user.role == UserRole.ADMIN:
            allowed = await is_photo_awaiting_moderation(session, photo_id)
    copy = await _find_copy(session, photo_id, size) if allowed else None
    await session.commit()
    return await _read_copy(copy) if copy else None
