"""Закрытые ответы нельзя кешировать. Отсутствие файла и отсутствие доступа равнозначны."""

from collections.abc import Awaitable
from datetime import UTC, datetime

from fastapi import APIRouter, Response
from fastapi.responses import RedirectResponse

from app.core.dependencies import SessionDep
from app.core.file_storage import FileStorageError
from app.core.identifiers import parse_uuid
from app.modules.auth.dependencies import CurrentUserOrNoneDep
from app.modules.photos.domain.photo import PHOTO_CONTENT_TYPE, PRIVATE_PHOTOS, PUBLIC_PHOTOS, PhotoSize
from app.modules.site.features.view_photo.service import view_private_photo, view_public_photo

router = APIRouter()
_HEADERS = {"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"}


async def _response(read: Awaitable[bytes | str | None]) -> Response:
    try:
        content = await read
    except TimeoutError:
        return Response(status_code=503, headers=_HEADERS)
    except FileStorageError:
        content = None
    if not content:
        return Response(status_code=404, headers=_HEADERS)
    if isinstance(content, str):
        return RedirectResponse(content, status_code=307, headers=_HEADERS)
    return Response(content, media_type=PHOTO_CONTENT_TYPE, headers=_HEADERS)


@router.api_route(PUBLIC_PHOTOS + "/{photo_id}/{size}.webp", methods=["GET", "HEAD"], include_in_schema=False)
async def public_photo(photo_id: str, size: str, session: SessionDep) -> Response:
    identifier = parse_uuid(photo_id)
    if identifier is None or size not in PhotoSize:
        return Response(status_code=404, headers=_HEADERS)
    return await _response(view_public_photo(session, identifier, PhotoSize(size), datetime.now(UTC)))


@router.api_route(PRIVATE_PHOTOS + "/{photo_id}/{size}.webp", methods=["GET", "HEAD"], include_in_schema=False)
async def private_photo(photo_id: str, size: str, session: SessionDep, user: CurrentUserOrNoneDep) -> Response:
    identifier = parse_uuid(photo_id)
    if identifier is None or size not in PhotoSize:
        return Response(status_code=404, headers=_HEADERS)
    response = await _response(view_private_photo(session, identifier, PhotoSize(size), user))
    response.headers["Cross-Origin-Resource-Policy"] = "same-origin"
    return response
