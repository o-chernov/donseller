"""POST задания по снимкам, записи или их сочетанию. Допуск проверяется до чтения."""

import uuid
from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Request, Response
from starlette.datastructures import UploadFile
from starlette.requests import ClientDisconnect

from app.core.client_ip import client_ip
from app.core.csrf import CSRF_HEADER_NAME, CsrfTokenInvalid, is_csrf_valid
from app.core.dependencies import SessionDep
from app.core.form_values import form_text, form_texts
from app.core.identifiers import parse_uuid
from app.core.rate_limit import InMemoryRateLimiter
from app.modules.auth.dependencies import SellerDep
from app.modules.product_by_photo.dependencies import available_models
from app.modules.product_by_photo.domain.errors import (
    AssistanceUnavailable,
    InvalidMaterials,
    RequestLimitReached,
)
from app.modules.product_by_photo.domain.inputs import MAX_RECORDING_BYTES
from app.modules.product_by_photo.domain.settings import MAX_JOB_PHOTOS, AvailableModels
from app.modules.seller_app.domain.assistance_action import action_key
from app.modules.seller_app.features.request_product_suggestion.service import (
    AcceptedSuggestion,
    SuggestionSubmission,
    request_product_suggestion,
)

router = APIRouter(prefix="/api")
SUGGESTIONS_PER_IP = InMemoryRateLimiter(max_attempts=30, window_seconds=60)
MAX_FORM_BYTES = 16 * 1024
FIELDS = {"action_token", "request_key", "settings_version"}


async def _read_submission(
    request: Request, seller_id: uuid.UUID, point_id: uuid.UUID, *, voice_available: bool,
) -> SuggestionSubmission:
    """Повторяется только photo_ids. Допустим один файл и только в recording."""
    content_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    size = request.headers.get("content-length", "")
    maximum = MAX_FORM_BYTES + (MAX_RECORDING_BYTES if voice_available else 0)
    if (
        content_type != "multipart/form-data" or not size.isascii() or not size.isdecimal()
        or len(size) > len(str(maximum)) or not 0 < int(size) <= maximum
    ):
        raise InvalidMaterials()
    async with request.form(
        max_files=int(voice_available), max_fields=len(FIELDS) + MAX_JOB_PHOTOS, max_part_size=2048,
    ) as form:
        materials = set(form) - FIELDS
        if not materials or not materials <= {"photo_ids", "recording"}:
            raise InvalidMaterials()
        if any(len(form.getlist(field)) != 1 for field in FIELDS):
            raise InvalidMaterials()
        audio = form.get("recording")
        if "recording" in form and (len(form.getlist("recording")) != 1 or not isinstance(audio, UploadFile)):
            raise InvalidMaterials()
        if audio is None and int(size) > MAX_FORM_BYTES:
            raise InvalidMaterials()
        if any(isinstance(value, UploadFile) and name != "recording" for name, value in form.multi_items()):
            raise InvalidMaterials()
        key = parse_uuid(form_text(form, "request_key"))
        version = form_text(form, "settings_version")
        if key is None or not (version.isascii() and version.isdecimal() and len(version) <= 10):
            raise InvalidMaterials()
        return SuggestionSubmission(
            request_key=action_key(
                form_text(form, "action_token"), seller_id, point_id, key, datetime.now(UTC)
            ),
            settings_version=int(version),
            photo_ids=form_texts(form, "photo_ids"),
            recording=await audio.read(MAX_RECORDING_BYTES + 1) if isinstance(audio, UploadFile) else None,
        )


@router.post(
    "/points/{point_id}/product-by-photo/suggestions", status_code=202,
    response_model=AcceptedSuggestion,
)
async def request_product_suggestion_endpoint(
    request: Request, point_id: str, response: Response, session: SessionDep, seller: SellerDep,
    models: Annotated[AvailableModels, Depends(available_models)],
) -> AcceptedSuggestion:
    """Принять действие с CSRF. Вызов исполнителя остаётся в воркере."""
    if not is_csrf_valid(request, request.headers.get(CSRF_HEADER_NAME, "")):
        raise CsrfTokenInvalid()
    if retry := SUGGESTIONS_PER_IP.hit(client_ip(request)):
        raise RequestLimitReached(retry_after_seconds=retry)
    # После отката сборки в БД могут остаться включённые условия, а в старой
    # вкладке — действующая подпись. До чтения материалов проверяем и сборку.
    if not models.generation_available:
        raise AssistanceUnavailable()
    point = parse_uuid(point_id)
    if point is None:
        raise InvalidMaterials()
    response.headers["Cache-Control"] = "private, no-store"
    seller_id = seller.id
    try:
        return await request_product_suggestion(
            session, seller_id, point,
            lambda: _read_submission(request, seller_id, point, voice_available=models.voice_available),
            available=models,
        )
    except ClientDisconnect:
        raise InvalidMaterials() from None
