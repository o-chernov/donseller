"""Решения по афишам. Выбор вкладки, загрузчика и фрагмента очереди — в pages.py."""

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, Response

from app.core.dependencies import SessionDep
from app.core.form_values import form_text
from app.core.identifiers import parse_uuid
from app.core.show_more import normalize_shown
from app.modules.auth.dependencies import AdminDep
from app.modules.catalog.domain.moderation import ModeratedItemKind
from app.modules.management_app.features.moderation.pages import _decide, _queue_page
from app.modules.management_app.features.moderation.service import (
    QUEUE_PORTION_SIZE,
    approve_banner,
    reject_banner,
)

router = APIRouter(include_in_schema=False)


@router.get("/account/moderation/banners", response_class=HTMLResponse)
async def banner_queue_page(
    request: Request,
    session: SessionDep,
    admin: AdminDep,
    shown: str | None = None,
    notice: str | None = None,
) -> Response:
    """Общая _queue_page с порцией афиш, тремя счётчиками, noindex и no-store."""
    return await _queue_page(
        request,
        session,
        admin,
        ModeratedItemKind.STOREFRONT_BANNER,
        normalize_shown(shown, QUEUE_PORTION_SIZE),
        notice,
    )


@router.post("/account/moderation/banners/{banner_id}/approve", response_class=HTMLResponse)
async def approve_banner_form(
    request: Request, session: SessionDep, admin: AdminDep, banner_id: str
) -> Response:
    """Через _decide проверить CSRF, передать admin.id, parse_uuid и версию в approve_banner.

    При конфликте показать обновлённую очередь. При успехе вернуться к строке.
    """
    form = await request.form()
    return await _decide(
        request,
        session,
        admin,
        ModeratedItemKind.STOREFRONT_BANNER,
        form_text(form, "shown"),
        form_text(form, "row"),
        form_text(form, "csrf_token"),
        "banner_approved",
        lambda: approve_banner(
            session, admin.id, parse_uuid(banner_id), form_text(form, "requested_at")
        ),
    )


@router.post("/account/moderation/banners/{banner_id}/reject", response_class=HTMLResponse)
async def reject_banner_form(
    request: Request, session: SessionDep, admin: AdminDep, banner_id: str
) -> Response:
    """Через _decide проверить CSRF и передать версию, причину и комментарий в reject_banner.

    Ошибки отобразить на вкладке афиш. После успеха перейти к следующей записи.
    """
    form = await request.form()
    return await _decide(
        request,
        session,
        admin,
        ModeratedItemKind.STOREFRONT_BANNER,
        form_text(form, "shown"),
        form_text(form, "row"),
        form_text(form, "csrf_token"),
        "banner_rejected",
        lambda: reject_banner(
            session,
            admin.id,
            parse_uuid(banner_id),
            form_text(form, "requested_at"),
            form_text(form, "reason"),
            form_text(form, "comment"),
        ),
    )
