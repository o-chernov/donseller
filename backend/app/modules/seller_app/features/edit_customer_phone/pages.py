from datetime import UTC, datetime

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from app.core.csrf import CsrfTokenInvalid, is_csrf_valid
from app.core.dependencies import SessionDep
from app.core.errors import AppError
from app.core.form_values import form_text
from app.core.identifiers import parse_uuid
from app.core.templating import render_form_page
from app.modules.auth.dependencies import SellerDep
from app.modules.catalog.domain.errors import TradePointNotFound
from app.modules.seller_app.features.edit_customer_phone.service import (
    load_customer_phone_form,
    remove_customer_phone,
    save_customer_phone,
)

router = APIRouter(include_in_schema=False)


async def _page(
    request: Request,
    session: SessionDep,
    seller: SellerDep,
    trade_point_id: str,
    value: str | None = None,
    error: AppError | None = None,
) -> Response:
    try:
        contact = await load_customer_phone_form(session, seller.id, parse_uuid(trade_point_id))
    except TradePointNotFound as exc:
        return render_form_page(
            request, "seller_app/templates/not_found.html", {"current_user": seller}, [exc]
        )
    response = render_form_page(
        request,
        "seller_app/features/edit_customer_phone/phone.html",
        {
            "current_user": seller,
            "contact": contact,
            "value": contact.phone if value is None else value,
        },
        [error] if error else [],
    )
    response.headers["Cache-Control"] = "no-store"
    return response


@router.get("/account/points/{trade_point_id}/phone", response_class=HTMLResponse)
async def edit_customer_phone_page(
    request: Request, session: SessionDep, seller: SellerDep, trade_point_id: str
) -> Response:
    """Форма своей точки с пояснением публичности, статусом и причиной отказа.

    Чужая точка даёт 404. Контакт не попадает в адрес, no-store для ответа.
    """
    return await _page(request, session, seller, trade_point_id)


@router.post("/account/points/{trade_point_id}/phone", response_class=HTMLResponse)
async def save_customer_phone_form(
    request: Request, session: SessionDep, seller: SellerDep, trade_point_id: str
) -> Response:
    """Принять либо номер для сохранения, либо подтверждённое удаление его версии."""
    form = await request.form()
    if not is_csrf_valid(request, form_text(form, "csrf_token")):
        return await _page(request, session, seller, trade_point_id, error=CsrfTokenInvalid())
    phone = form.get("phone")
    point_id = parse_uuid(trade_point_id)
    try:
        if "remove_revision" in form:
            revision = parse_uuid(form_text(form, "remove_revision"))
            if not revision or "phone" in form:
                return Response(status_code=400)
            await remove_customer_phone(session, seller.id, point_id, revision)
        elif isinstance(phone, str):
            await save_customer_phone(session, seller.id, point_id, phone, datetime.now(UTC))
        else:
            return Response(status_code=400)
    except AppError as error:
        return await _page(request, session, seller, trade_point_id, phone, error)
    return RedirectResponse(f"/account/points/{point_id}?notice=phone_saved#storefront", status_code=303)
