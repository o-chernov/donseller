from pathlib import Path

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates

# Главный сайт donseller.ru: страницы на шаблонах Jinja2.
# Пути строим от этого файла, чтобы не зависеть от папки, из которой
# запущено приложение
BASE_DIR = Path(__file__).parent
STATIC_DIR = BASE_DIR / "static"

templates = Jinja2Templates(directory=BASE_DIR / "templates")

# Страницы сайта — не часть API, в документацию их не включаем
router = APIRouter(include_in_schema=False)


@router.get("/", response_class=HTMLResponse)
def home(request: Request) -> HTMLResponse:
    return templates.TemplateResponse(request, "home.html")
