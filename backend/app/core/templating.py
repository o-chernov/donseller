from collections.abc import Iterable
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from fastapi.templating import Jinja2Templates
from starlette.requests import Request
from starlette.responses import Response

from app.core.csrf import csrf_token_for
from app.core.errors import AppError

# Шаблоны страниц лежат в модулях рядом со своими роутерами. Ищем их от папки
# app/modules, поэтому имя шаблона — путь от неё: "auth/features/login/login.html".
# Автоэкранирование Jinja2Templates включает только для .html, .htm и .xml,
# поэтому все шаблоны страниц — .html, а тексты писем — .txt
TEMPLATES_ROOT_DIR = Path(__file__).parent.parent / "modules"


# CSRF-токен — в каждом шаблоне страницы: формы берут его отсюда
def _csrf_context(request: Request) -> dict[str, str]:
    return {"csrf_token": csrf_token_for(request)}


templates = Jinja2Templates(directory=TEMPLATES_ROOT_DIR, context_processors=[_csrf_context])

# Время для людей — по Москве: в Донецке и городах ДНР то же время.
# Летнего времени в Москве нет с 2014 года, поэтому смещение постоянное.
# В базе и в коде время — UTC, пояс нужен только для показа
DISPLAY_TIMEZONE = timezone(timedelta(hours=3))


# Дата и время для страниц: «02.12.2026 18:40»
def display_datetime(value: datetime) -> str:
    return value.astimezone(DISPLAY_TIMEZONE).strftime("%d.%m.%Y %H:%M")


# Только дата: «02.12.2026»
def display_date(value: datetime) -> str:
    return value.astimezone(DISPLAY_TIMEZONE).strftime("%d.%m.%Y")


templates.env.filters["display_datetime"] = display_datetime
templates.env.filters["display_date"] = display_date


# Ошибки формы для шаблона: по полям и общие для всей формы
def form_errors_context(errors: list[AppError]) -> dict[str, Any]:
    return {
        "field_errors": {error.field: error for error in errors if error.field},
        "form_errors": [error for error in errors if not error.field],
    }


# Страница с формой и ошибками. HTTP-статус — по первой ошибке; если среди
# ошибок есть лимит попыток — ещё и заголовок Retry-After
def render_form_page(
    request: Request,
    template_name: str,
    context: dict[str, Any],
    errors: Iterable[AppError] = (),
) -> Response:
    errors = list(errors)
    headers = {}
    for error in errors:
        retry_after_seconds = error.params.get("retry_after_seconds")
        if retry_after_seconds is not None:
            headers["Retry-After"] = str(retry_after_seconds)
    return templates.TemplateResponse(
        request,
        template_name,
        {**context, **form_errors_context(errors)},
        status_code=errors[0].status_code if errors else 200,
        headers=headers,
    )


# Текст письма из шаблона .txt (без экранирования: это не HTML)
def render_text(template_name: str, **context: Any) -> str:
    return templates.env.get_template(template_name).render(**context)


# HTML-письмо из шаблона .html: данные в нём экранируются автоматически
def render_html(template_name: str, **context: Any) -> str:
    return templates.env.get_template(template_name).render(**context)
