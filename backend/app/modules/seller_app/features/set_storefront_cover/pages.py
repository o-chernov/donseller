from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from app.core.csrf import is_csrf_valid
from app.core.dependencies import SessionDep
from app.core.form_values import form_text
from app.core.identifiers import parse_uuid
from app.core.templating import render_form_page
from app.modules.auth.dependencies import SellerDep
from app.modules.catalog.domain.errors import TradePointNotFound
from app.modules.seller_app.features.set_storefront_cover.service import (
    set_storefront_cover,
)

router = APIRouter(include_in_schema=False)


@router.post("/account/points/{trade_point_id}/cover", response_class=HTMLResponse)
async def set_storefront_cover_form(
    request: Request, session: SessionDep, seller: SellerDep, trade_point_id: str
) -> Response:
    """Проверить CSRF и явное значение флага. Передать seller.id и parse_uuid в сервис.

    Ошибка доступа даёт 404. При успехе вернуть 303 в «Мою точку».
    """
    form = await request.form()
    if not is_csrf_valid(request, form_text(form, "csrf_token")):
        return Response(status_code=403)
    value = form_text(form, "enabled")
    if value not in ("0", "1"):
        return Response(status_code=400)
    point_id = parse_uuid(trade_point_id)
    try:
        await set_storefront_cover(session, seller.id, point_id, value == "1")
    except TradePointNotFound as error:
        return render_form_page(
            request, "seller_app/templates/not_found.html", {"current_user": seller}, [error]
        )
    return RedirectResponse(f"/account/points/{point_id}#storefront", status_code=303)
