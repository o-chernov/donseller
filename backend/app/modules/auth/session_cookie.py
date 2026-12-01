from starlette.requests import Request
from starlette.responses import RedirectResponse, Response

from app.core.cookies import delete_cookie, queue_cookie, queue_cookie_deletion, set_cookie
from app.core.csrf import set_new_csrf_token
from app.modules.auth.domain.user_session import SESSION_LIFETIME

# Cookie входа. В ней только случайный ключ сессии, в базе — его sha256
SESSION_COOKIE_NAME = "__Host-session"
_SESSION_COOKIE_MAX_AGE_SECONDS = int(SESSION_LIFETIME.total_seconds())


def read_session_token(request: Request) -> str | None:
    return request.cookies.get(SESSION_COOKIE_NAME) or None


def set_session_cookie(response: Response, token: str) -> None:
    set_cookie(response, SESSION_COOKIE_NAME, token, _SESSION_COOKIE_MAX_AGE_SECONDS)


def delete_session_cookie(response: Response) -> None:
    delete_cookie(response, SESSION_COOKIE_NAME)


# После входа, регистрации или нового пароля: cookie новой сессии, новый
# CSRF-токен (прежний видели до входа) и переход на страницу
def signed_in_redirect(session_token: str, location: str) -> RedirectResponse:
    response = RedirectResponse(location, status_code=303)
    set_session_cookie(response, session_token)
    set_new_csrf_token(response)
    return response


# Для зависимостей: они не держат ответ в руках (см. core/cookies.py)
def queue_session_cookie(request: Request, token: str) -> None:
    queue_cookie(request, SESSION_COOKIE_NAME, token, _SESSION_COOKIE_MAX_AGE_SECONDS)


def queue_session_cookie_deletion(request: Request) -> None:
    queue_cookie_deletion(request, SESSION_COOKIE_NAME)
