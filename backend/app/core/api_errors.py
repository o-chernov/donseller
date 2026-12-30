import logging
import uuid
from collections.abc import Mapping
from http import HTTPStatus
from typing import Any

from fastapi import FastAPI
from fastapi.encoders import jsonable_encoder
from fastapi.exception_handlers import (
    http_exception_handler,
    request_validation_exception_handler,
)
from fastapi.exceptions import RequestValidationError
from starlette.datastructures import Headers
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import JSONResponse, PlainTextResponse, Response
from starlette.types import ASGIApp, Receive, Scope, Send

from app.core.errors import AppError

# Ошибки API. Любая ошибка под /api/ — JSON одной формы:
#   {"error": {"code": "PHOTOS_TOO_SMALL", "params": {…}, "request_id": "…"}}
# Текст для человека подставляет клиент по code и params. request_id создаёт
# сервер: по нему ошибку сервера можно найти в логе. Страниц сайта это
# не касается: у них ошибки и переходы прежние

logger = logging.getLogger(__name__)

API_PATH_PREFIX = "/api/"


def is_api_request(request: Request) -> bool:
    return request.scope["path"].startswith(API_PATH_PREFIX)


def _error_response(
    code: str,
    status_code: int,
    params: Mapping[str, Any] | None = None,
    headers: Mapping[str, str] | None = None,
    cause: Exception | None = None,
) -> JSONResponse:
    request_id = uuid.uuid4().hex
    if status_code >= 500:
        logger.error("Ошибка API %s, request_id %s", code, request_id, exc_info=cause)
    error = {"code": code, "params": jsonable_encoder(params or {}), "request_id": request_id}
    # Даже 404 может означать временную недоступность чужого или истёкшего задания.
    return JSONResponse(
        {"error": error}, status_code=status_code,
        headers={"Cache-Control": "private, no-store", **(headers or {})},
    )


# Ответ API на ошибку приложения: код, статус и параметры — из её класса.
# Если у ошибки есть срок, после которого можно повторить, — и Retry-After
def api_error_response(error: AppError) -> JSONResponse:
    retry_after_seconds = error.params.get("retry_after_seconds")
    headers = {"Retry-After": str(retry_after_seconds)} if retry_after_seconds is not None else None
    return _error_response(error.code, error.status_code, error.params, headers, cause=error)


# Ошибки без своего класса (404, 405, 413 и другие от Starlette): код —
# стандартное имя статуса
def _status_response(status_code: int, headers: Mapping[str, str] | None = None) -> JSONResponse:
    return _error_response(HTTPStatus(status_code).name, status_code, headers=headers)


# Страницы ловят ошибки приложения сами. Не поймали — это ошибка в коде,
# и она идёт дальше как любая другая
async def _handle_app_error(request: Request, error: AppError) -> Response:
    if not is_api_request(request):
        raise error
    return api_error_response(error)


async def _handle_http_exception(request: Request, error: HTTPException) -> Response:
    if not is_api_request(request):
        return await http_exception_handler(request, error)
    return _status_response(error.status_code, error.headers)


# Какие поля запроса не прошли проверку — без введённых значений
async def _handle_validation_error(request: Request, error: RequestValidationError) -> Response:
    if not is_api_request(request):
        return await request_validation_exception_handler(request, error)
    fields = [".".join(str(part) for part in item["loc"]) for item in error.errors()]
    return _error_response("VALIDATION_FAILED", 422, {"fields": fields})


# Непредвиденная ошибка. Текст исключения наружу не уходит, след ошибки
# пишет в лог сам сервер (uvicorn)
async def _handle_unexpected_error(request: Request, error: Exception) -> Response:
    if not is_api_request(request):
        return PlainTextResponse("Internal Server Error", status_code=500)
    return _status_response(500)


def install_api_error_handlers(app: FastAPI) -> None:
    app.add_exception_handler(AppError, _handle_app_error)
    app.add_exception_handler(HTTPException, _handle_http_exception)
    app.add_exception_handler(RequestValidationError, _handle_validation_error)
    app.add_exception_handler(Exception, _handle_unexpected_error)


# Слишком большой запрос к API — тоже JSON. Стандартный ограничитель
# (RequestBodyLimitMiddleware) отвечает на объявленную длину обычным текстом,
# поэтому такой запрос отсекаем раньше него. Запрос без объявленной длины
# он обрывает при чтении, и ответ собирает _handle_http_exception
class ApiRequestSizeMiddleware:
    def __init__(self, app: ASGIApp, max_body_size: int) -> None:
        self.app = app
        self.max_body_size = max_body_size

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if (
            scope["type"] == "http"
            and scope["path"].startswith(API_PATH_PREFIX)
            and self._declared_size(scope) > self.max_body_size
        ):
            await _status_response(413)(scope, receive, send)
            return
        await self.app(scope, receive, send)

    @staticmethod
    def _declared_size(scope: Scope) -> int:
        try:
            return int(Headers(scope=scope).get("content-length", "0"))
        except ValueError:
            return 0
