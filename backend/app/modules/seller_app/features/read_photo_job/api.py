"""Опрос задания в кабинете продавца."""

from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Request, Response

from app.core.client_ip import client_ip
from app.core.dependencies import SessionDep
from app.core.identifiers import parse_uuid
from app.core.rate_limit import InMemoryRateLimiter
from app.modules.auth.dependencies import SellerDep
from app.modules.product_by_photo.dependencies import available_models
from app.modules.product_by_photo.domain.errors import JobUnavailable, RequestLimitReached
from app.modules.product_by_photo.domain.settings import AvailableModels
from app.modules.seller_app.features.read_photo_job.service import PhotoJobView, read_photo_job

router = APIRouter(prefix="/api")
JOB_READS_PER_IP = InMemoryRateLimiter(max_attempts=240, window_seconds=60)


@router.get("/points/{point_id}/product-by-photo/jobs/{job_id}", response_model=PhotoJobView)
async def read_photo_job_endpoint(
    request: Request, point_id: str, job_id: str, response: Response,
    session: SessionDep, seller: SellerDep,
    models: Annotated[AvailableModels, Depends(available_models)],
) -> PhotoJobView:
    """Только состояние, разрешённые поля, безопасная причина и текущий остаток."""
    if retry := JOB_READS_PER_IP.hit(client_ip(request)):
        raise RequestLimitReached(retry_after_seconds=retry)
    if not models.generation_available:
        raise JobUnavailable()
    response.headers["Cache-Control"] = "private, no-store"
    return await read_photo_job(
        session, seller.id, parse_uuid(point_id), parse_uuid(job_id), datetime.now(UTC),
        voice_available=models.voice_available,
    )
