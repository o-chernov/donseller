"""Чтение результата заполнения без доступа к внутренним материалам задания."""

import uuid
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError
from app.modules.product_by_photo.domain.access import (
    PhotoAssistanceAccess,
    ensure_job_owner,
    find_job_settings,
    job_access,
)
from app.modules.product_by_photo.domain.errors import JobUnavailable
from app.modules.product_by_photo.domain.job import JobResult, find_job_result


@dataclass(frozen=True)
class PhotoJobView:
    """Доступное продавцу состояние, разрешённые поля результата и свежий остаток."""

    job_id: uuid.UUID
    result: JobResult
    access: PhotoAssistanceAccess


async def read_photo_job(
    session: AsyncSession,
    seller_id: uuid.UUID,
    trade_point_id: uuid.UUID | None,
    job_id: uuid.UUID | None,
    now: datetime,
    *, voice_available: bool = False,
) -> PhotoJobView:
    """Прочитать только своё задание в указанной точке до срока выдачи результата.

    Повторно проверить продавца и допуск точки. Неизвестный, чужой или
    истёкший id даёт JobUnavailable. Не загружать запись, не менять квоту,
    не запускать повторную генерацию и не вызывать другой срез продавца.
    """
    if trade_point_id is None or job_id is None:
        raise JobUnavailable()
    try:
        await ensure_job_owner(session, seller_id, trade_point_id)
    except AppError:
        raise JobUnavailable() from None
    result = await find_job_result(session, seller_id, trade_point_id, job_id, now)
    settings = await find_job_settings(session, voice_available=voice_available)
    access = await job_access(session, seller_id, settings, now)
    return PhotoJobView(job_id, result, access)
