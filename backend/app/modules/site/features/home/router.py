from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse

from app.core.templating import templates

# Страницы сайта — не часть API, в документацию их не включаем
router = APIRouter(include_in_schema=False)


@router.get("/", response_class=HTMLResponse)
def home_page(request: Request) -> HTMLResponse:
    return templates.TemplateResponse(request, "site/features/home/home.html")
