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
from app.modules.auth.domain.errors import TooManyAttempts
from app.modules.auth.features.login.service import log_in
from app.modules.auth.session_cookie import read_session_token, signed_in_redirect

TEMPLATE = "auth/features/login/login.html"

# С одного IP — не больше 30 попыток входа за 15 минут. Лимит на один email
# строже (10), он в базе. Лимит по IP щедрый: мобильные операторы выводят
# многих абонентов через один адрес
LOGIN_ATTEMPTS_PER_IP = InMemoryRateLimiter(max_attempts=30, window_seconds=15 * 60)

# Страницы сайта — не часть API, в документацию их не включаем
router = APIRouter(include_in_schema=False)


@router.get("/login", response_class=HTMLResponse)
async def login_page(request: Request, current_user: CurrentUserOrNoneDep) -> Response:
    if current_user is not None:
        return RedirectResponse("/account", status_code=303)
    return render_form_page(request, TEMPLATE, {"form": {}})


@router.post("/login", response_class=HTMLResponse)
async def login_form(
    request: Request,
    session: SessionDep,
    email: Annotated[str, Form()] = "",
    password: Annotated[str, Form()] = "",
    csrf_token: Annotated[str, Form()] = "",
) -> Response:
    # При ошибке email возвращается в форму. Пароль — никогда
    form = {"email": email}

    if not is_csrf_valid(request, csrf_token):
        return render_form_page(request, TEMPLATE, {"form": form}, [CsrfTokenInvalid()])
    retry_after_seconds = LOGIN_ATTEMPTS_PER_IP.hit(client_ip(request))
    if retry_after_seconds is not None:
        return render_form_page(
            request,
            TEMPLATE,
            {"form": form},
            [TooManyAttempts(retry_after_seconds=retry_after_seconds)],
        )

    try:
        session_token = await log_in(
            session, email, password, read_session_token(request), datetime.now(UTC)
        )
    except AppError as error:
        return render_form_page(request, TEMPLATE, {"form": form}, [error])

    return signed_in_redirect(session_token, "/account")
