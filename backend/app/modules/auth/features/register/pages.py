from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from app.core.client_ip import client_ip
from app.core.csrf import CsrfTokenInvalid, is_csrf_valid
from app.core.dependencies import SessionDep
from app.core.errors import AppError, ValidationFailed
from app.core.rate_limit import InMemoryRateLimiter
from app.core.templating import render_form_page
from app.modules.auth.dependencies import CurrentUserOrNoneDep
from app.modules.auth.domain.errors import TooManyAttempts
from app.modules.auth.domain.user import ROLES_AVAILABLE_AT_REGISTRATION
from app.modules.auth.features.register.service import register_user
from app.modules.auth.session_cookie import read_session_token, signed_in_redirect

TEMPLATE = "auth/features/register/register.html"

# Регистраций с одного IP — не больше 10 в час. Лимит щедрый: мобильные
# операторы выводят многих абонентов через один адрес
REGISTRATION_ATTEMPTS_PER_IP = InMemoryRateLimiter(max_attempts=10, window_seconds=60 * 60)

# Страницы сайта — не часть API, в документацию их не включаем
router = APIRouter(include_in_schema=False)


# ?role=seller — с лендинга «Стать продавцом»: роль уже отмечена. Без
# параметра или с чужим значением ничего не отмечено — человек выбирает сам
@router.get("/register", response_class=HTMLResponse)
async def register_page(
    request: Request, current_user: CurrentUserOrNoneDep, role: str | None = None
) -> Response:
    if current_user is not None:
        return RedirectResponse("/account", status_code=303)
    form = {"role": role} if role in ROLES_AVAILABLE_AT_REGISTRATION else {}
    return render_form_page(request, TEMPLATE, {"form": form})


# Поля формы — строки по умолчанию пустые: проверяет их сервис,
# а не FastAPI (иначе пустое поле дало бы ответ 422 в JSON)
@router.post("/register", response_class=HTMLResponse)
async def register_form(
    request: Request,
    session: SessionDep,
    email: Annotated[str, Form()] = "",
    password: Annotated[str, Form()] = "",
    role: Annotated[str, Form()] = "",
    personal_data_consent: Annotated[str, Form()] = "",
    csrf_token: Annotated[str, Form()] = "",
) -> Response:
    # При ошибке введённое возвращается в форму. Пароль — никогда
    form = {"email": email, "role": role, "personal_data_consent": bool(personal_data_consent)}

    if not is_csrf_valid(request, csrf_token):
        return render_form_page(request, TEMPLATE, {"form": form}, [CsrfTokenInvalid()])
    retry_after_seconds = REGISTRATION_ATTEMPTS_PER_IP.hit(client_ip(request))
    if retry_after_seconds is not None:
        return render_form_page(
            request,
            TEMPLATE,
            {"form": form},
            [TooManyAttempts(retry_after_seconds=retry_after_seconds)],
        )

    try:
        session_token = await register_user(
            session,
            email,
            password,
            role,
            bool(personal_data_consent),
            read_session_token(request),
            datetime.now(UTC),
        )
    except ValidationFailed as failure:
        return render_form_page(request, TEMPLATE, {"form": form}, failure.errors)
    except AppError as error:
        return render_form_page(request, TEMPLATE, {"form": form}, [error])

    return signed_in_redirect(session_token, "/account")
