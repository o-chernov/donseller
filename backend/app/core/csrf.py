import secrets
from urllib.parse import urlsplit

from starlette.requests import Request
from starlette.responses import Response

from app.core.cookies import queue_cookie, set_cookie
from app.core.errors import AppError
from app.core.settings import settings

# Защита форм от отправки с чужого сайта (CSRF). Случайный токен лежит
# в cookie и в скрытом поле каждой формы. Чужой сайт может заставить браузер
# отправить форму, но не может прочитать cookie и подставить токен в поле.
# Запросы скриптов к API передают тот же токен заголовком: его проверяют
# раньше, чем читают тело запроса с файлом
CSRF_COOKIE_NAME = "__Host-csrf"
CSRF_FORM_FIELD = "csrf_token"
CSRF_HEADER_NAME = "X-CSRF-Token"
CSRF_COOKIE_MAX_AGE_SECONDS = 365 * 24 * 60 * 60
_CSRF_STATE_KEY = "csrf_token"

# Наш адрес в том виде, в каком браузер присылает его в заголовке Origin
_frontend_url = urlsplit(settings.FRONTEND_URL)
SITE_ORIGIN = f"{_frontend_url.scheme}://{_frontend_url.netloc}"


# Форма пришла не с нашей страницы или страница устарела
class CsrfTokenInvalid(AppError):
    code = "CSRF_TOKEN_INVALID"
    status_code = 403


def new_csrf_token() -> str:
    return secrets.token_urlsafe(32)


# Токен для форм страницы: из cookie, а если её ещё нет — новый
# (cookie допишет PendingCookiesMiddleware)
def csrf_token_for(request: Request) -> str:
    state = request.scope.setdefault("state", {})
    token = state.get(_CSRF_STATE_KEY) or request.cookies.get(CSRF_COOKIE_NAME)
    if not token:
        token = new_csrf_token()
        queue_cookie(request, CSRF_COOKIE_NAME, token, CSRF_COOKIE_MAX_AGE_SECONDS)
    state[_CSRF_STATE_KEY] = token
    return token


# После входа токен меняется: токен, который видели до входа, больше не действует
def set_new_csrf_token(response: Response) -> None:
    set_cookie(response, CSRF_COOKIE_NAME, new_csrf_token(), CSRF_COOKIE_MAX_AGE_SECONDS)


# Запрос пришёл с нашего сайта: Origin, если браузер его прислал, — наш адрес,
# а токен из поля или заголовка совпадает с cookie. Сравнение — за постоянное
# время.
# Origin «null» браузер присылает и со своей страницы, если сайт просит
# не сообщать, откуда пришёл запрос (Referrer-Policy: no-referrer). Его
# считаем отсутствием заголовка: решает токен, а без нашей cookie
# (с чужого сайта браузер её не приложит) запрос всё равно не пройдёт
def is_csrf_valid(request: Request, submitted_token: str) -> bool:
    origin = request.headers.get("origin")
    if origin is not None and origin != "null" and origin != SITE_ORIGIN:
        return False
    cookie_token = request.cookies.get(CSRF_COOKIE_NAME, "")
    if not cookie_token or not submitted_token:
        return False
    return secrets.compare_digest(cookie_token.encode(), submitted_token.encode())
