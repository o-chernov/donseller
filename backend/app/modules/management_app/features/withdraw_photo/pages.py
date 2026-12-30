from datetime import UTC, datetime

from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse, Response

from app.core.csrf import is_csrf_valid
from app.core.dependencies import SessionDep
from app.core.form_values import form_text
from app.core.identifiers import parse_uuid
from app.modules.auth.dependencies import AdminDep
from app.modules.management_app.features.withdraw_photo.service import withdraw_photo

router = APIRouter(include_in_schema=False)


@router.post("/account/moderation/photos/withdraw")
async def withdraw(request: Request, session: SessionDep, admin: AdminDep) -> Response:
    form = await request.form()
    if not is_csrf_valid(request, form_text(form, "csrf_token")):
        return Response(status_code=403)
    photo_id = parse_uuid(form_text(form, "photo_id").strip())
    accepted = await withdraw_photo(session, admin.id, photo_id, datetime.now(UTC))
    notice = "photo_withdrawn" if accepted else "photo_not_found"
    return RedirectResponse(f"/account/moderation?notice={notice}", status_code=303)
