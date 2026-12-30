from collections.abc import Awaitable, Callable
from typing import Annotated
from urllib.parse import urlencode

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.csrf import CsrfTokenInvalid, is_csrf_valid
from app.core.dependencies import SessionDep
from app.core.errors import AppError, ValidationFailed
from app.core.identifiers import parse_uuid
from app.core.show_more import normalize_shown
from app.core.templating import render_form_page
from app.modules.auth.dependencies import AdminDep
from app.modules.auth.domain.user import User
from app.modules.catalog.dependencies import available_review_models
from app.modules.catalog.domain.moderation import (
    REJECTION_COMMENT_MAX_LENGTH,
    REJECTION_REASONS,
    ModeratedItemKind,
)
from app.modules.management_app.features.moderation.opinions import ask_for_opinion, save_opinion_settings
from app.modules.management_app.features.moderation.service import (
    QUEUE_PORTION_SIZE,
    approve_product,
    approve_trade_point,
    dismiss_photo_risk,
    load_banner_queue,
    load_late_reviews,
    load_product_queue,
    load_trade_point_queue,
    parse_requested_at,
    reject_product,
    reject_trade_point,
)

TEMPLATE = "management_app/features/moderation/moderation.html"

# У каждой вкладки собственный адрес и загрузчик.
QUEUE_PATHS = {
    ModeratedItemKind.TRADE_POINT: "/account/moderation",
    ModeratedItemKind.PRODUCT: "/account/moderation/products",
    ModeratedItemKind.STOREFRONT_BANNER: "/account/moderation/banners",
}

# Страницы сайта — не часть API, в документацию их не включаем
router = APIRouter(include_in_schema=False)


# Вкладка очереди с ошибками действия или без. Уведомление (?notice=…)
# шаблон показывает только по известному коду, остальные просто не видны.
# no-store и noindex: очередь видят только админы
async def _queue_page(
    request: Request,
    session: AsyncSession,
    admin: User,
    tab: ModeratedItemKind,
    shown: int,
    notice: str | None = None,
    errors: list[AppError] | None = None,
) -> Response:
    loaders = {
        ModeratedItemKind.TRADE_POINT: load_trade_point_queue,
        ModeratedItemKind.STOREFRONT_BANNER: load_banner_queue,
    }
    if tab == ModeratedItemKind.PRODUCT:
        queue = await load_product_queue(session, shown, available_review_models())
    else:
        queue = await loaders[tab](session, shown)
    response = render_form_page(
        request,
        TEMPLATE,
        {
            "current_user": admin,
            "tab": tab,
            "queue": queue,
            "late_reviews": await load_late_reviews(session, shown),
            "queue_path": QUEUE_PATHS[tab],
            "shown": shown,
            "portion_size": QUEUE_PORTION_SIZE,
            "rejection_reasons": REJECTION_REASONS[tab],
            "comment_max_length": REJECTION_COMMENT_MAX_LENGTH,
            "notice": notice,
        },
        errors or [],
    )
    response.headers["Cache-Control"] = "no-store"
    return response


@router.get("/account/moderation", response_class=HTMLResponse)
async def trade_point_queue_page(
    request: Request,
    session: SessionDep,
    admin: AdminDep,
    shown: str | None = None,
    notice: str | None = None,
) -> Response:
    return await _queue_page(
        request,
        session,
        admin,
        ModeratedItemKind.TRADE_POINT,
        normalize_shown(shown, QUEUE_PORTION_SIZE),
        notice,
    )


@router.get("/account/moderation/products", response_class=HTMLResponse)
async def product_queue_page(
    request: Request,
    session: SessionDep,
    admin: AdminDep,
    shown: str | None = None,
    notice: str | None = None,
) -> Response:
    return await _queue_page(
        request,
        session,
        admin,
        ModeratedItemKind.PRODUCT,
        normalize_shown(shown, QUEUE_PORTION_SIZE),
        notice,
    )


# Номер записи в списке — для прокрутки после действия. Не число — без прокрутки
def _row_number(raw_row: str) -> int | None:
    return int(raw_row) if raw_row.isdecimal() and len(raw_row) <= 7 else None


# Действие над записью очереди. После него — та же вкладка той же длины,
# уведомление и прокрутка к записи с тем же номером: решённая ушла
# из очереди, на её месте следующая. При ошибке — очередь заново с текстом
# ошибки: запись могла измениться или пропасть
async def _decide(
    request: Request,
    session: AsyncSession,
    admin: User,
    tab: ModeratedItemKind,
    raw_shown: str,
    raw_row: str,
    csrf_token: str,
    notice: str,
    decide: Callable[[], Awaitable[None]],
    *,
    background: bool = False,
) -> Response:
    shown = normalize_shown(raw_shown, QUEUE_PORTION_SIZE)
    if not is_csrf_valid(request, csrf_token):
        return await _queue_page(request, session, admin, tab, shown, errors=[CsrfTokenInvalid()])
    try:
        await decide()
    except ValidationFailed as failure:
        return await _queue_page(request, session, admin, tab, shown, errors=failure.errors)
    except AppError as error:
        return await _queue_page(request, session, admin, tab, shown, errors=[error])
    if background:
        response = await _queue_page(request, session, admin, tab, shown, notice)
        response.status_code = 202
        return response
    row_number = _row_number(raw_row)
    fragment = f"#item-{row_number}" if row_number else ""
    query = urlencode({"shown": shown, "notice": notice})
    return RedirectResponse(f"{QUEUE_PATHS[tab]}?{query}{fragment}", status_code=303)


@router.post("/account/moderation/products/opinion-settings", response_class=HTMLResponse)
async def configure_opinions(
    request: Request,
    session: SessionDep,
    admin: AdminDep,
    version: Annotated[str, Form()] = "",
    enabled: Annotated[str, Form()] = "",
    provider: Annotated[str, Form()] = "",
    model: Annotated[str, Form()] = "",
    daily_limit: Annotated[str, Form()] = "",
    shown: Annotated[str, Form()] = "",
    csrf_token: Annotated[str, Form()] = "",
) -> Response:
    return await _decide(
        request, session, admin, ModeratedItemKind.PRODUCT, shown, "", csrf_token, "opinion_settings_saved",
        lambda: save_opinion_settings(
            session, available_review_models(), version=version, enabled=enabled,
            provider=provider, model=model, daily_limit=daily_limit,
        ),
    )


@router.post("/account/moderation/products/{product_id}/opinion", response_class=HTMLResponse, status_code=202)
async def request_product_opinion(
    request: Request,
    session: SessionDep,
    admin: AdminDep,
    product_id: str,
    requested_at: Annotated[str, Form()] = "",
    version: Annotated[str, Form()] = "",
    shown: Annotated[str, Form()] = "",
    csrf_token: Annotated[str, Form()] = "",
) -> Response:
    return await _decide(
        request, session, admin, ModeratedItemKind.PRODUCT, shown, "", csrf_token, "opinion_requested",
        lambda: ask_for_opinion(
            session, parse_uuid(product_id), parse_requested_at(requested_at), version, available_review_models(),
        ),
        background=True,
    )


# Одобрить и отклонить. Id из адреса разбираем сами: кривой id — «не найдено»,
# а не JSON 422 с введённым значением. requested_at — время отправки записи
# на проверку, каким его видел админ: решение применится только к этой версии


@router.post("/account/moderation/photos/{photo_id}/dismiss-risk", response_class=HTMLResponse)
async def dismiss_photo_risk_form(
    request: Request,
    session: SessionDep,
    admin: AdminDep,
    photo_id: str,
    tab: Annotated[str, Form()] = "",
    requested_at: Annotated[str, Form()] = "",
    shown: Annotated[str, Form()] = "",
    row: Annotated[str, Form()] = "",
    csrf_token: Annotated[str, Form()] = "",
) -> Response:
    """Вернуться только на известную вкладку проверки."""
    section = next((kind for kind in QUEUE_PATHS if kind == tab), ModeratedItemKind.TRADE_POINT)
    return await _decide(
        request, session, admin, section, shown, row, csrf_token, "photo_checked",
        lambda: dismiss_photo_risk(session, parse_uuid(photo_id), requested_at),
    )


@router.post("/account/moderation/trade-points/{trade_point_id}/approve", response_class=HTMLResponse)
async def approve_trade_point_form(
    request: Request,
    session: SessionDep,
    admin: AdminDep,
    trade_point_id: str,
    requested_at: Annotated[str, Form()] = "",
    shown: Annotated[str, Form()] = "",
    row: Annotated[str, Form()] = "",
    csrf_token: Annotated[str, Form()] = "",
) -> Response:
    return await _decide(
        request,
        session,
        admin,
        ModeratedItemKind.TRADE_POINT,
        shown,
        row,
        csrf_token,
        "trade_point_approved",
        lambda: approve_trade_point(session, admin.id, parse_uuid(trade_point_id), requested_at),
    )


@router.post("/account/moderation/trade-points/{trade_point_id}/reject", response_class=HTMLResponse)
async def reject_trade_point_form(
    request: Request,
    session: SessionDep,
    admin: AdminDep,
    trade_point_id: str,
    requested_at: Annotated[str, Form()] = "",
    reason: Annotated[str, Form()] = "",
    comment: Annotated[str, Form()] = "",
    shown: Annotated[str, Form()] = "",
    row: Annotated[str, Form()] = "",
    csrf_token: Annotated[str, Form()] = "",
) -> Response:
    return await _decide(
        request,
        session,
        admin,
        ModeratedItemKind.TRADE_POINT,
        shown,
        row,
        csrf_token,
        "trade_point_rejected",
        lambda: reject_trade_point(
            session, admin.id, parse_uuid(trade_point_id), requested_at, reason, comment
        ),
    )


@router.post("/account/moderation/products/{product_id}/approve", response_class=HTMLResponse)
async def approve_product_form(
    request: Request,
    session: SessionDep,
    admin: AdminDep,
    product_id: str,
    requested_at: Annotated[str, Form()] = "",
    shown: Annotated[str, Form()] = "",
    row: Annotated[str, Form()] = "",
    csrf_token: Annotated[str, Form()] = "",
) -> Response:
    return await _decide(
        request,
        session,
        admin,
        ModeratedItemKind.PRODUCT,
        shown,
        row,
        csrf_token,
        "product_approved",
        lambda: approve_product(session, admin.id, parse_uuid(product_id), requested_at),
    )


@router.post("/account/moderation/products/{product_id}/reject", response_class=HTMLResponse)
async def reject_product_form(
    request: Request,
    session: SessionDep,
    admin: AdminDep,
    product_id: str,
    requested_at: Annotated[str, Form()] = "",
    reason: Annotated[str, Form()] = "",
    comment: Annotated[str, Form()] = "",
    shown: Annotated[str, Form()] = "",
    row: Annotated[str, Form()] = "",
    csrf_token: Annotated[str, Form()] = "",
) -> Response:
    return await _decide(
        request,
        session,
        admin,
        ModeratedItemKind.PRODUCT,
        shown,
        row,
        csrf_token,
        "product_rejected",
        lambda: reject_product(
            session, admin.id, parse_uuid(product_id), requested_at, reason, comment
        ),
    )
