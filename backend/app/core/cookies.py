from starlette.requests import Request
from starlette.responses import Response
from starlette.types import ASGIApp, Message, Receive, Scope, Send

# Все cookie сайта — с префиксом __Host-: только для этого адреса, только
# по HTTPS, без Domain и с Path=/, поэтому поддомены их не подменят.
# HttpOnly — скрипты страницы их не читают. SameSite=Lax — при отправке
# формы с чужого сайта браузер их не приложит
_COOKIE_ATTRIBUTES = {"path": "/", "secure": True, "httponly": True, "samesite": "lax"}

# Ключ в scope["state"], куда зависимости складывают cookie для ответа.
# В этом же словаре хранится request.state
_PENDING_COOKIES_STATE_KEY = "pending_set_cookie_headers"


def set_cookie(response: Response, name: str, value: str, max_age: int) -> None:
    response.set_cookie(name, value, max_age=max_age, **_COOKIE_ATTRIBUTES)


def delete_cookie(response: Response, name: str) -> None:
    response.delete_cookie(name, **_COOKIE_ATTRIBUTES)


# Зависимость не видит итоговый ответ, если роутер возвращает его сам
# (TemplateResponse): FastAPI переносит cookie из зависимостей только в ответы,
# которые собирает сам. Поэтому зависимость кладёт cookie в очередь запроса,
# а PendingCookiesMiddleware дописывает их в ответ
def queue_cookie(request: Request, name: str, value: str, max_age: int) -> None:
    helper_response = Response()
    set_cookie(helper_response, name, value, max_age)
    _queue_set_cookie_header(request, name, helper_response)


def queue_cookie_deletion(request: Request, name: str) -> None:
    helper_response = Response()
    delete_cookie(helper_response, name)
    _queue_set_cookie_header(request, name, helper_response)


def _queue_set_cookie_header(request: Request, name: str, helper_response: Response) -> None:
    pending = request.scope.setdefault("state", {}).setdefault(_PENDING_COOKIES_STATE_KEY, {})
    for header_name, header_value in helper_response.raw_headers:
        if header_name == b"set-cookie":
            # По одному имени — одна cookie: последняя просьба побеждает
            pending[name] = header_value


def _cookie_name(set_cookie_header: bytes) -> str:
    return set_cookie_header.split(b"=", 1)[0].strip().decode("latin-1")


# Дописывает в ответ cookie из очереди запроса. Если роутер сам выставил
# cookie с тем же именем, побеждает роутер: он знает итог запроса
class PendingCookiesMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        # Словарь состояния создаём заранее, чтобы приложение писало в тот же
        state = scope.setdefault("state", {})

        async def send_with_pending_cookies(message: Message) -> None:
            pending: dict[str, bytes] = state.get(_PENDING_COOKIES_STATE_KEY, {})
            if message["type"] == "http.response.start" and pending:
                headers = list(message.get("headers", []))
                set_by_route = {
                    _cookie_name(value) for name, value in headers if name == b"set-cookie"
                }
                headers += [
                    (b"set-cookie", value)
                    for name, value in pending.items()
                    if name not in set_by_route
                ]
                message = {**message, "headers": headers}
            await send(message)

        await self.app(scope, receive, send_with_pending_cookies)
