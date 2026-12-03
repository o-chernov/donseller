from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from app.core.client_ip import client_ip
from app.core.csrf import CsrfTokenInvalid, is_csrf_valid
from app.core.dependencies import SessionDep
from app.core.errors import AppError
from app.core.rate_limit import InMemoryRateLimiter
from app.core.templating import render_form_page
from app.modules.auth.dependencies import CurrentUserOrNoneDep
from app.modules.auth.domain.errors import PasswordResetLinkInvalid, TooManyAttempts
from app.modules.auth.features.password_reset.service import (
    check_password_reset_link,
    request_password_reset,
    reset_password,
)
from app.modules.auth.session_cookie import read_session_token, signed_in_redirect

REQUEST_TEMPLATE = "auth/features/password_reset/request.html"
NEW_PASSWORD_TEMPLATE = "auth/features/password_reset/new_password.html"

# Запросов сброса с одного IP — не больше 10 в час
PASSWORD_RESET_REQUESTS_PER_IP = InMemoryRateLimiter(max_attempts=10, window_seconds=60 * 60)

# Страницы сайта — не часть API, в документацию их не включаем
router = APIRouter(include_in_schema=False)


@router.get("/password-reset", response_class=HTMLResponse)
async def password_reset_page(
    request: Request, current_user: CurrentUserOrNoneDep, sent: bool = False
) -> Response:
    if current_user is not None:
        return RedirectResponse("/account", status_code=303)
    return render_form_page(request, REQUEST_TEMPLATE, {"form": {}, "sent": sent})


# Ответ всегда один — «если email зарегистрирован, письмо отправлено»
@router.post("/password-reset", response_class=HTMLResponse)
async def password_reset_form(
    request: Request,
    session: SessionDep,
    email: Annotated[str, Form()] = "",
    csrf_token: Annotated[str, Form()] = "",
) -> Response:
    form = {"email": email}
    if not is_csrf_valid(request, csrf_token):
        return render_form_page(request, REQUEST_TEMPLATE, {"form": form}, [CsrfTokenInvalid()])
    retry_after_seconds = PASSWORD_RESET_REQUESTS_PER_IP.hit(client_ip(request))
    if retry_after_seconds is not None:
        return render_form_page(
            request,
            REQUEST_TEMPLATE,
            {"form": form},
            [TooManyAttempts(retry_after_seconds=retry_after_seconds)],
        )

    await request_password_reset(session, email)
    return RedirectResponse("/password-reset?sent=true", status_code=303)


# Ссылка из письма: форма нового пароля, если ссылка ещё действует
@router.get("/password-reset/new", response_class=HTMLResponse)
async def new_password_page(request: Request, session: SessionDep, token: str = "") -> Response:
    try:
        await check_password_reset_link(session, token, datetime.now(UTC))
    except PasswordResetLinkInvalid as error:
        return render_form_page(request, NEW_PASSWORD_TEMPLATE, {"link_invalid": True}, [error])
    return render_form_page(request, NEW_PASSWORD_TEMPLATE, {"token": token})


@router.post("/password-reset/new", response_class=HTMLResponse)
async def new_password_form(
    request: Request,
    session: SessionDep,
    token: Annotated[str, Form()] = "",
    password: Annotated[str, Form()] = "",
    csrf_token: Annotated[str, Form()] = "",
) -> Response:
    if not is_csrf_valid(request, csrf_token):
        return render_form_page(
            request, NEW_PASSWORD_TEMPLATE, {"token": token}, [CsrfTokenInvalid()]
        )

    try:
        session_token = await reset_password(
            session, token, password, read_session_token(request), datetime.now(UTC)
        )
    except PasswordResetLinkInvalid as error:
        return render_form_page(request, NEW_PASSWORD_TEMPLATE, {"link_invalid": True}, [error])
    except AppError as error:
        return render_form_page(request, NEW_PASSWORD_TEMPLATE, {"token": token}, [error])

    return signed_in_redirect(session_token, "/account?notice=password_changed")
