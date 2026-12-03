from typing import Annotated

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from app.core.csrf import is_csrf_valid
from app.core.dependencies import SessionDep
from app.core.errors import AppError
from app.core.rate_limit import InMemoryRateLimiter
from app.core.templating import templates
from app.modules.auth.dependencies import CurrentUserDep, CurrentUserOrNoneDep
from app.modules.auth.features.confirm_email.service import (
    confirm_email,
    request_email_confirmation,
)

TEMPLATE = "auth/features/confirm_email/confirm_email.html"

# «Отправить ещё раз» — не больше 3 писем на пользователя за 15 минут
CONFIRMATION_RESENDS_PER_USER = InMemoryRateLimiter(max_attempts=3, window_seconds=15 * 60)

# Страницы сайта — не часть API, в документацию их не включаем
router = APIRouter(include_in_schema=False)


# Ссылка из письма. Открыть её можно и без входа: в ней подписанный токен
@router.get("/confirm-email", response_class=HTMLResponse)
async def confirm_email_page(
    request: Request,
    session: SessionDep,
    current_user: CurrentUserOrNoneDep,
    token: str = "",
) -> Response:
    try:
        await confirm_email(session, token)
    except AppError as error:
        return templates.TemplateResponse(
            request,
            TEMPLATE,
            {"confirmed": False, "current_user": current_user},
            status_code=error.status_code,
        )
    return templates.TemplateResponse(
        request, TEMPLATE, {"confirmed": True, "current_user": current_user}
    )


# Кнопка «Отправить ещё раз» в кабинете. Итог показывает кабинет
@router.post("/confirm-email/resend")
async def resend_confirmation_form(
    request: Request,
    session: SessionDep,
    user: CurrentUserDep,
    csrf_token: Annotated[str, Form()] = "",
) -> RedirectResponse:
    if not is_csrf_valid(request, csrf_token):
        return RedirectResponse("/account", status_code=303)
    if CONFIRMATION_RESENDS_PER_USER.hit(str(user.id)) is not None:
        return RedirectResponse("/account?notice=resend_limited", status_code=303)

    await request_email_confirmation(session, user)
    return RedirectResponse("/account?notice=confirmation_sent", status_code=303)
