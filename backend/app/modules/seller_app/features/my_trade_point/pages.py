import re
import uuid
from datetime import UTC, datetime
from urllib.parse import urlencode

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.csrf import CsrfTokenInvalid, is_csrf_valid
from app.core.dependencies import SessionDep
from app.core.errors import AppError
from app.core.form_values import FormValues, form_text
from app.core.identifiers import parse_uuid
from app.core.templating import DISPLAY_TIMEZONE, render_form_page
from app.modules.auth.dependencies import SellerDep
from app.modules.auth.domain.user import User
from app.modules.catalog.dependencies import storefront_url
from app.modules.catalog.domain.errors import ProductNotFound, TradePointNotFound
from app.modules.catalog.domain.opening_hours import WEEKDAYS
from app.modules.seller_app.features.my_trade_point.service import (
    PRODUCTS_PORTION_SIZE,
    ProductFilters,
    change_availability,
    change_visibility,
    delete_point_product,
    find_home_trade_point_id,
    load_trade_point_page,
    parse_filters,
)

TRADE_POINT_TEMPLATE = "seller_app/features/my_trade_point/trade_point.html"
NO_TRADE_POINT_TEMPLATE = "seller_app/features/my_trade_point/no_trade_point.html"
NOT_FOUND_TEMPLATE = "seller_app/templates/not_found.html"

# Уведомление (?notice=…) передаём дальше при редиректе, только если это
# код из латинских букв и подчёркиваний: в адрес не попадёт ничего чужого.
# Текст по коду показывает шаблон, неизвестные коды не видны
_NOTICE_PATTERN = re.compile(r"[a-z_]{1,40}")

# Страницы сайта — не часть API, в документацию их не включаем
router = APIRouter(include_in_schema=False)


# no-store: после выхода браузер не покажет страницу кабинета из кэша
def _no_store(response: Response) -> Response:
    response.headers["Cache-Control"] = "no-store"
    return response


def _not_found(request: Request, seller: User, error: AppError) -> Response:
    return _no_store(
        render_form_page(request, NOT_FOUND_TEMPLATE, {"current_user": seller}, [error])
    )


async def _trade_point_page(
    request: Request,
    session: AsyncSession,
    seller: User,
    trade_point_id: uuid.UUID | None,
    filters: ProductFilters,
    notice: str | None = None,
    errors: list[AppError] | None = None,
) -> Response:
    now = datetime.now(UTC)
    try:
        page = await load_trade_point_page(session, seller.id, trade_point_id, filters, now)
    except TradePointNotFound as error:
        return _not_found(request, seller, error)
    return _no_store(
        render_form_page(
            request,
            TRADE_POINT_TEMPLATE,
            {
                "current_user": seller,
                "page": page,
                "public_url": storefront_url(page.storefront.public_slug) if page.storefront.public_slug else None,
                "notice": notice,
                "weekdays": WEEKDAYS,
                # «Сегодня 07:00–16:00» — день недели по Москве
                "today": WEEKDAYS[now.astimezone(DISPLAY_TIMEZONE).weekday()],
                "portion_size": PRODUCTS_PORTION_SIZE,
            },
            errors or [],
        )
    )


# «Моя точка» из меню: нет точки — приглашение создать, есть — её страница
@router.get("/account/points", response_class=HTMLResponse)
async def my_trade_points_page(
    request: Request, session: SessionDep, seller: SellerDep, notice: str | None = None
) -> Response:
    trade_point_id = await find_home_trade_point_id(session, seller.id)
    if trade_point_id is None:
        return _no_store(
            render_form_page(
                request, NO_TRADE_POINT_TEMPLATE, {"current_user": seller, "notice": notice}
            )
        )
    query = f"?{urlencode({'notice': notice})}" if notice and _NOTICE_PATTERN.fullmatch(notice) else ""
    return RedirectResponse(f"/account/points/{trade_point_id}{query}", status_code=303)


@router.get("/account/points/{trade_point_id}", response_class=HTMLResponse)
async def trade_point_page(
    request: Request,
    session: SessionDep,
    seller: SellerDep,
    trade_point_id: str,
    q: str | None = None,
    category: str | None = None,
    availability: str | None = None,
    moderation: str | None = None,
    visibility: str | None = None,
    shown: str | None = None,
    notice: str | None = None,
) -> Response:
    filters = parse_filters(
        search=q,
        category=category,
        availability=availability,
        moderation=moderation,
        visibility=visibility,
        shown=shown,
    )
    return await _trade_point_page(
        request, session, seller, parse_uuid(trade_point_id), filters, notice
    )


# Быстрые действия в строке товара. Фильтр списка приходит скрытыми полями
# формы: после действия — тот же список на том же месте


def _filters_from_form(form: FormValues) -> ProductFilters:
    return parse_filters(
        search=form_text(form, "q"),
        category=form_text(form, "category"),
        availability=form_text(form, "availability"),
        moderation=form_text(form, "moderation"),
        visibility=form_text(form, "visibility"),
        shown=form_text(form, "shown"),
    )


def _back_to_list(
    trade_point_id: uuid.UUID,
    filters: ProductFilters,
    *,
    anchor: str | None = None,
    notice: str | None = None,
) -> RedirectResponse:
    params = filters.query_params()
    if notice is not None:
        params["notice"] = notice
    query = f"?{urlencode(params)}" if params else ""
    fragment = f"#{anchor}" if anchor else ""
    return RedirectResponse(f"/account/points/{trade_point_id}{query}{fragment}", status_code=303)


@router.post("/account/points/{trade_point_id}/products/{product_id}/availability", response_class=HTMLResponse)
async def product_availability_form(
    request: Request, session: SessionDep, seller: SellerDep, trade_point_id: str, product_id: str
) -> Response:
    form = await request.form()
    filters = _filters_from_form(form)
    trade_point_uuid, product_uuid = parse_uuid(trade_point_id), parse_uuid(product_id)
    if not is_csrf_valid(request, form_text(form, "csrf_token")):
        return await _trade_point_page(
            request, session, seller, trade_point_uuid, filters, errors=[CsrfTokenInvalid()]
        )
    try:
        await change_availability(
            session, seller.id, trade_point_uuid, product_uuid, form_text(form, "value")
        )
    except (TradePointNotFound, ProductNotFound) as error:
        return _not_found(request, seller, error)
    except AppError as error:
        return await _trade_point_page(
            request, session, seller, trade_point_uuid, filters, errors=[error]
        )
    return _back_to_list(trade_point_uuid, filters, anchor=f"product-{product_uuid}")


@router.post("/account/points/{trade_point_id}/products/{product_id}/visibility", response_class=HTMLResponse)
async def product_visibility_form(
    request: Request, session: SessionDep, seller: SellerDep, trade_point_id: str, product_id: str
) -> Response:
    form = await request.form()
    filters = _filters_from_form(form)
    trade_point_uuid, product_uuid = parse_uuid(trade_point_id), parse_uuid(product_id)
    if not is_csrf_valid(request, form_text(form, "csrf_token")):
        return await _trade_point_page(
            request, session, seller, trade_point_uuid, filters, errors=[CsrfTokenInvalid()]
        )
    try:
        await change_visibility(
            session, seller.id, trade_point_uuid, product_uuid, form_text(form, "value")
        )
    except (TradePointNotFound, ProductNotFound) as error:
        return _not_found(request, seller, error)
    except AppError as error:
        return await _trade_point_page(
            request, session, seller, trade_point_uuid, filters, errors=[error]
        )
    return _back_to_list(trade_point_uuid, filters, anchor=f"product-{product_uuid}")


@router.post("/account/points/{trade_point_id}/products/{product_id}/delete", response_class=HTMLResponse)
async def product_delete_form(
    request: Request, session: SessionDep, seller: SellerDep, trade_point_id: str, product_id: str
) -> Response:
    form = await request.form()
    filters = _filters_from_form(form)
    trade_point_uuid = parse_uuid(trade_point_id)
    if not is_csrf_valid(request, form_text(form, "csrf_token")):
        return await _trade_point_page(
            request, session, seller, trade_point_uuid, filters, errors=[CsrfTokenInvalid()]
        )
    try:
        deleted = await delete_point_product(
            session, seller.id, trade_point_uuid, parse_uuid(product_id)
        )
    except TradePointNotFound as error:
        return _not_found(request, seller, error)
    return _back_to_list(
        trade_point_uuid, filters, notice="product_deleted" if deleted else None
    )
