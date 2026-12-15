from datetime import UTC, datetime

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from app.core.csrf import CsrfTokenInvalid, is_csrf_valid
from app.core.dependencies import SessionDep
from app.core.errors import AppError
from app.core.form_values import form_text
from app.core.identifiers import parse_uuid
from app.core.show_more import normalize_shown
from app.core.templating import render_form_page
from app.modules.auth.dependencies import AdminDep
from app.modules.catalog.domain.errors import ModerationItemChanged
from app.modules.catalog.domain.moderation import (
    REJECTION_COMMENT_MAX_LENGTH,
    ModerationVerdict,
)
from app.modules.management_app.features.review_customer_phone.service import (
    load_phone_queue,
    review_customer_phone,
)

router = APIRouter(include_in_schema=False)


PORTION = 50


async def _page(
    request: Request, session: SessionDep, admin: AdminDep, shown: int, error: AppError | None = None
) -> Response:
    response = render_form_page(
        request,
        "management_app/features/review_customer_phone/queue.html",
        {
            "current_user": admin,
            "queue": await load_phone_queue(session, shown),
            "shown": shown,
            "portion": PORTION,
            "comment_max_length": REJECTION_COMMENT_MAX_LENGTH,
        },
        [error] if error else [],
    )
    response.headers["Cache-Control"] = "no-store"
    return response


@router.get("/account/customer-phones", response_class=HTMLResponse)
async def phone_queue_page(
    request: Request, session: SessionDep, admin: AdminDep, shown: str | None = None
) -> Response:
    """Показать администратору порцию ожидающих контактов с no-store и noindex."""
    return await _page(request, session, admin, normalize_shown(shown, PORTION))


@router.post("/account/customer-phones/{trade_point_id}/review", response_class=HTMLResponse)
async def review_customer_phone_form(
    request: Request, session: SessionDep, admin: AdminDep, trade_point_id: str
) -> Response:
    """Проверить CSRF и явный вердикт. Неверное значение не означает одобрение.

    Передать admin.id, версию из формы, решение, причину и now UTC. При конфликте
    обновить очередь, при успехе вернуть 303. Номер не передавать в форме и URL.
    """
    form = await request.form()
    shown = normalize_shown(form_text(form, "shown"), PORTION)
    try:
        if not is_csrf_valid(request, form_text(form, "csrf_token")):
            raise CsrfTokenInvalid()
        try:
            verdict = ModerationVerdict(form_text(form, "verdict"))
        except ValueError:
            raise ModerationItemChanged() from None
        await review_customer_phone(
            session,
            admin.id,
            parse_uuid(trade_point_id),
            parse_uuid(form_text(form, "revision")),
            verdict,
            form_text(form, "reason"),
            datetime.now(UTC),
        )
    except AppError as error:
        return await _page(request, session, admin, shown, error)
    return RedirectResponse(f"/account/customer-phones?shown={shown}", status_code=303)
