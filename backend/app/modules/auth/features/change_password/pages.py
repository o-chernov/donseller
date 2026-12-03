from datetime import UTC, datetime
from typing import Annotated, Any

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from app.core.csrf import CsrfTokenInvalid, is_csrf_valid
from app.core.dependencies import SessionDep
from app.core.errors import AppError
from app.core.templating import render_form_page
from app.modules.auth.dependencies import ActiveUserDep
from app.modules.auth.domain.user import User
from app.modules.auth.features.change_password.service import (
    confirm_password_change,
    has_pending_password_change,
    request_password_change,
    resend_password_change_code,
)
from app.modules.auth.session_cookie import signed_in_redirect

PASSWORD_FORM_TEMPLATE = "auth/features/change_password/change_password.html"
CODE_FORM_TEMPLATE = "auth/features/change_password/confirm_code.html"

# Страницы сайта — не часть API, в документацию их не включаем
router = APIRouter(include_in_schema=False)


# Страница смены пароля с ошибками или без. no-store: это страница кабинета
def _page(
    request: Request,
    template_name: str,
    user: User,
    errors: list[AppError] | None = None,
    **context: Any,
) -> Response:
    response = render_form_page(
        request, template_name, {"current_user": user, **context}, errors or []
    )
    response.headers["Cache-Control"] = "no-store"
    return response


# Шаг 1: текущий и новый пароль
@router.get("/account/settings/password", response_class=HTMLResponse)
async def change_password_page(request: Request, user: ActiveUserDep) -> Response:
    return _page(request, PASSWORD_FORM_TEMPLATE, user)


@router.post("/account/settings/password", response_class=HTMLResponse)
async def change_password_form(
    request: Request,
    session: SessionDep,
    user: ActiveUserDep,
    current_password: Annotated[str, Form()] = "",
    password: Annotated[str, Form()] = "",
    csrf_token: Annotated[str, Form()] = "",
) -> Response:
    if not is_csrf_valid(request, csrf_token):
        return _page(request, PASSWORD_FORM_TEMPLATE, user, [CsrfTokenInvalid()])
    try:
        await request_password_change(session, user, current_password, password, datetime.now(UTC))
    except AppError as error:
        return _page(request, PASSWORD_FORM_TEMPLATE, user, [error])
    return RedirectResponse("/account/settings/password/confirm", status_code=303)


# Шаг 2: код из письма. Без начатой смены — обратно к шагу 1
@router.get("/account/settings/password/confirm", response_class=HTMLResponse)
async def confirm_code_page(
    request: Request, session: SessionDep, user: ActiveUserDep, sent: bool = False
) -> Response:
    if not await has_pending_password_change(session, user, datetime.now(UTC)):
        return RedirectResponse("/account/settings/password", status_code=303)
    return _page(request, CODE_FORM_TEMPLATE, user, sent=sent)


@router.post("/account/settings/password/confirm", response_class=HTMLResponse)
async def confirm_code_form(
    request: Request,
    session: SessionDep,
    user: ActiveUserDep,
    code: Annotated[str, Form()] = "",
    csrf_token: Annotated[str, Form()] = "",
) -> Response:
    if not is_csrf_valid(request, csrf_token):
        return _page(request, CODE_FORM_TEMPLATE, user, [CsrfTokenInvalid()])
    try:
        session_token = await confirm_password_change(session, user, code, datetime.now(UTC))
    except AppError as error:
        return _page(request, CODE_FORM_TEMPLATE, user, [error])
    return signed_in_redirect(session_token, "/account/settings?notice=password_changed")


# Новый код вместо прежнего
@router.post("/account/settings/password/resend", response_class=HTMLResponse)
async def resend_code_form(
    request: Request,
    session: SessionDep,
    user: ActiveUserDep,
    csrf_token: Annotated[str, Form()] = "",
) -> Response:
    if not is_csrf_valid(request, csrf_token):
        return _page(request, CODE_FORM_TEMPLATE, user, [CsrfTokenInvalid()])
    try:
        await resend_password_change_code(session, user, datetime.now(UTC))
    except AppError as error:
        return _page(request, CODE_FORM_TEMPLATE, user, [error])
    return RedirectResponse("/account/settings/password/confirm?sent=true", status_code=303)
