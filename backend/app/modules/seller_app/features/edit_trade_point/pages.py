from dataclasses import replace
from datetime import UTC, datetime

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.csrf import CsrfTokenInvalid, is_csrf_valid
from app.core.dependencies import SessionDep
from app.core.errors import AppError, ValidationFailed
from app.core.form_values import form_text
from app.core.identifiers import parse_uuid
from app.core.templating import render_form_page
from app.modules.auth.dependencies import SellerDep
from app.modules.auth.domain.user import User
from app.modules.catalog.domain.errors import TradePointNotFound
from app.modules.catalog.domain.trade_point import TradePointInput
from app.modules.seller_app.features.edit_trade_point.service import (
    delete_seller_trade_point,
    load_edit_form,
    update_trade_point,
)
from app.modules.seller_app.form_input import (
    avatar_field,
    photo_field,
    trade_point_form_choices,
    trade_point_input_from_form,
)

TEMPLATE = "seller_app/features/edit_trade_point/edit_trade_point.html"
NOT_FOUND_TEMPLATE = "seller_app/templates/not_found.html"

# Страницы сайта — не часть API, в документацию их не включаем
router = APIRouter(include_in_schema=False)


# Форма правки. values — введённое при ошибке, иначе данные точки.
# no-store: это страница кабинета
async def _page(
    request: Request,
    session: AsyncSession,
    seller: User,
    raw_trade_point_id: str,
    values: TradePointInput | None = None,
    errors: list[AppError] | None = None,
) -> Response:
    try:
        edit_form = await load_edit_form(session, seller.id, parse_uuid(raw_trade_point_id))
    except TradePointNotFound as error:
        response = render_form_page(
            request, NOT_FOUND_TEMPLATE, {"current_user": seller}, [error]
        )
    else:
        if values is not None:
            edit_form = replace(edit_form, values=values)
        response = render_form_page(
            request,
            TEMPLATE,
            {
                "current_user": seller,
                "edit_form": edit_form,
                "avatar_field": await avatar_field(session, seller.id, edit_form.values.avatar_photo_id),
                "photo_field": await photo_field(session, seller.id, edit_form.values.photo_ids, edit_form.photo_limits),
                "choices": trade_point_form_choices(),
            },
            errors or [],
        )
    response.headers["Cache-Control"] = "no-store"
    return response


@router.get("/account/points/{trade_point_id}/edit", response_class=HTMLResponse)
async def edit_trade_point_page(
    request: Request, session: SessionDep, seller: SellerDep, trade_point_id: str
) -> Response:
    return await _page(request, session, seller, trade_point_id)


@router.post("/account/points/{trade_point_id}/edit", response_class=HTMLResponse)
async def edit_trade_point_form(
    request: Request, session: SessionDep, seller: SellerDep, trade_point_id: str
) -> Response:
    form = await request.form()
    values = trade_point_input_from_form(form)
    if not is_csrf_valid(request, form_text(form, "csrf_token")):
        return await _page(request, session, seller, trade_point_id, values, [CsrfTokenInvalid()])
    try:
        sent_to_moderation = await update_trade_point(
            session, seller.id, parse_uuid(trade_point_id), values, datetime.now(UTC)
        )
    except ValidationFailed as failure:
        return await _page(request, session, seller, trade_point_id, values, failure.errors)
    except AppError as error:
        return await _page(request, session, seller, trade_point_id, values, [error])
    notice = "trade_point_resubmitted" if sent_to_moderation else "trade_point_saved"
    return RedirectResponse(
        f"/account/points/{parse_uuid(trade_point_id)}?notice={notice}", status_code=303
    )


# Удаление точки вместе с товарами. Повторный запрос — тот же редирект
# без уведомления
@router.post("/account/points/{trade_point_id}/delete", response_class=HTMLResponse)
async def delete_trade_point_form(
    request: Request, session: SessionDep, seller: SellerDep, trade_point_id: str
) -> Response:
    form = await request.form()
    if not is_csrf_valid(request, form_text(form, "csrf_token")):
        return await _page(request, session, seller, trade_point_id, errors=[CsrfTokenInvalid()])
    deleted = await delete_seller_trade_point(session, seller.id, parse_uuid(trade_point_id))
    location = "/account/points?notice=trade_point_deleted" if deleted else "/account/points"
    return RedirectResponse(location, status_code=303)
