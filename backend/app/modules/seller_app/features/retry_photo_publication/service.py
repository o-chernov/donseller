"""Ручной повтор доставки без изменения решения и повторной оплаты ИИ."""

import uuid
from datetime import datetime

from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.catalog.domain.photo_access import retryable_photos
from app.modules.catalog.domain.photo_publication import PhotoPublication, notify_publication
from app.modules.catalog.domain.trade_point import find_seller_trade_point


async def retry_publication(
    session: AsyncSession, seller_id: uuid.UUID, point_id: uuid.UUID | None, now: datetime,
) -> None:
    point = await find_seller_trade_point(session, seller_id, point_id)
    jobs = await session.scalars(
        retryable_photos(point.id, seller_id, now)
        .order_by(PhotoPublication.photo_id)
        .with_for_update(of=PhotoPublication, skip_locked=True)
    )
    for job in jobs:
        job.next_attempt_at = now
        notify_publication(session, job.photo_id)
    await session.commit()
