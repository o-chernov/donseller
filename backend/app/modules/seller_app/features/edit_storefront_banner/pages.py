from datetime import UTC, datetime

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from app.core.csrf import CsrfTokenInvalid, is_csrf_valid
from app.core.dependencies import SessionDep
from app.core.errors import AppError, ValidationFailed
from app.core.form_values import form_text, form_texts
from app.core.identifiers import parse_uuid
from app.core.templating import render_form_page
from app.modules.auth.dependencies import SellerDep
from app.modules.catalog.domain.errors import TradePointNotFound
from app.modules.catalog.domain.photo_set import PhotoLimits
from app.modules.catalog.domain.storefront_banner import BANNER_TITLE_LIMIT, BannerInput
from app.modules.seller_app.features.edit_storefront_banner.service import (
    load_banner_form,
    save_banner,
    set_banner_enabled,
)
from app.modules.seller_app.form_input import photo_field

router = APIRouter(include_in_schema=False)


async def _page(
    request: Request,
    session: SessionDep,
    seller: SellerDep,
    trade_point_id: str,
    values: BannerInput | None = None,
    errors: list[AppError] | None = None,
) -> Response:
    try:
        banner = await load_banner_form(
            session, seller.id, parse_uuid(trade_point_id), datetime.now(UTC)
        )
    except TradePointNotFound as error:
        return render_form_page(
            request, "seller_app/templates/not_found.html", {"current_user": seller}, [error]
        )
    raw = values or banner.values
    response = render_form_page(
        request,
        "seller_app/features/edit_storefront_banner/banner.html",
        {
            "current_user": seller,
            "banner": banner,
            "values": raw,
            "title_limit": BANNER_TITLE_LIMIT,
            "photos": await photo_field(session, seller.id, [raw.photo_id], PhotoLimits(1, 1)),
        },
        errors or [],
    )
    response.headers["Cache-Control"] = "no-store"
    return response


@router.get("/account/points/{trade_point_id}/banner", response_class=HTMLResponse)
async def edit_banner_page(
    request: Request, session: SessionDep, seller: SellerDep, trade_point_id: str
) -> Response:
    """Форма владельца с отказом, загрузкой одного фото и выбором локальной цели.

    Чужой id даёт 404. Использовать no-store, фото из существующей загрузки.
    """
    return await _page(request, session, seller, trade_point_id)


@router.post("/account/points/{trade_point_id}/banner", response_class=HTMLResponse)
async def save_banner_form(
    request: Request, session: SessionDep, seller: SellerDep, trade_point_id: str
) -> Response:
    """Проверить CSRF, собрать BannerInput, передать seller.id и один now UTC.

    При ошибке вернуть введённые поля владельцу, при успехе — 303 в кабинет.
    """
    form = await request.form()
    if not is_csrf_valid(request, form_text(form, "csrf_token")):
        return await _page(request, session, seller, trade_point_id, errors=[CsrfTokenInvalid()])
    photos = form_texts(form, "photo_ids")
    kind, _, target = form_text(form, "target").partition(":")
    raw = BannerInput(
        title=form_text(form, "title"),
        photo_id=photos[0] if len(photos) == 1 else "",
        first_day=form_text(form, "first_day"),
        last_day=form_text(form, "last_day"),
        product_id=target if kind == "product" else "",
        category_id=target if kind == "category" else "",
    )
    point_id = parse_uuid(trade_point_id)
    try:
        await save_banner(session, seller.id, point_id, raw, datetime.now(UTC))
    except ValidationFailed as exc:
        return await _page(request, session, seller, trade_point_id, raw, exc.errors)
    except AppError as error:
        return await _page(request, session, seller, trade_point_id, raw, [error])
    return RedirectResponse(
        f"/account/points/{point_id}?notice=banner_saved#storefront", status_code=303
    )


@router.post("/account/points/{trade_point_id}/banner/visibility", response_class=HTMLResponse)
async def set_banner_enabled_form(
    request: Request, session: SessionDep, seller: SellerDep, trade_point_id: str
) -> Response:
    """CSRF и явный флаг. Изменить только видимость своей афиши и вернуть 303."""
    form = await request.form()
    if not is_csrf_valid(request, form_text(form, "csrf_token")):
        return Response(status_code=403)
    value = form_text(form, "enabled")
    if value not in ("0", "1"):
        return Response(status_code=400)
    point_id = parse_uuid(trade_point_id)
    try:
        await set_banner_enabled(session, seller.id, point_id, value == "1")
    except TradePointNotFound as error:
        return render_form_page(
            request, "seller_app/templates/not_found.html", {"current_user": seller}, [error]
        )
    return RedirectResponse(f"/account/points/{point_id}#storefront", status_code=303)
