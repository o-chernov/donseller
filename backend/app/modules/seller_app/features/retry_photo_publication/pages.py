from datetime import UTC, datetime

from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse, Response

from app.core.csrf import is_csrf_valid
from app.core.dependencies import SessionDep
from app.core.form_values import form_text
from app.core.identifiers import parse_uuid
from app.modules.auth.dependencies import SellerDep
from app.modules.catalog.domain.errors import TradePointNotFound
from app.modules.seller_app.features.retry_photo_publication.service import retry_publication

router = APIRouter(include_in_schema=False)


@router.post("/account/points/{point_id}/photos/retry")
async def retry_photos(request: Request, session: SessionDep, seller: SellerDep, point_id: str) -> Response:
    if not is_csrf_valid(request, form_text(await request.form(), "csrf_token")):
        return Response(status_code=403)
    point = parse_uuid(point_id)
    try:
        await retry_publication(session, seller.id, point, datetime.now(UTC))
    except TradePointNotFound:
        return Response(status_code=404)
    return RedirectResponse(f"/account/points/{point}", status_code=303)
