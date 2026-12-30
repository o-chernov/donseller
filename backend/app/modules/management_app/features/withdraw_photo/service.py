"""Подтверждённое администратором изъятие действует на все размещения снимка."""

import uuid
from datetime import datetime

from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.catalog.domain.photo_access import has_approved_placement
from app.modules.catalog.domain.photo_publication import (
    PhotoPublication,
    notify_publication,
    request_publication,
)
from app.modules.photos.domain.photo import Photo, PhotoFileSource


async def withdraw_photo(
    session: AsyncSession, admin_id: uuid.UUID, photo_id: uuid.UUID | None, now: datetime,
) -> bool:
    """Скрыть одновременно с постановкой удаления, без ожидания хранилища.

    Незавершённый запрос в S3 может успеть записать файл. Его попытка сама
    перепроверит изъятие и удалит размеры. После падения это сделает сверка.
    """
    if photo_id is None:
        return False
    photo = await session.get(Photo, photo_id, with_for_update=True)
    if photo is None or photo.file_source == PhotoFileSource.DELETING:
        return False
    job = await session.get(PhotoPublication, photo_id)
    if photo.withdrawn_at is None:
        # На ручной паузе задание уже могло снять частичные копии.
        # По одному id нельзя изъять произвольный черновик.
        if photo.awaiting_delivery and job is None and not (
            photo.review_requested_at and photo.uploaded_by
            and await has_approved_placement(session, photo.id, photo.uploaded_by)
        ):
            return False
        photo.withdrawn_at = now
        photo.review_requested_at = None
        photo.withdrawn_by = admin_id
    # Повторный запрос запускает сверку без изменения автора и даты изъятия.
    if job is None:
        await request_publication(session, photo_id, now)
    elif job.attempt_id is None:
        job.next_attempt_at = now
        notify_publication(session, photo_id)
    await session.commit()
    return True
