from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse

from app.core.templating import templates

# Регистрация на сайте. Сейчас — только страница с формой: приём формы
# появится на шаге входа вместе с сессиями
router = APIRouter(include_in_schema=False)


@router.get("/register", response_class=HTMLResponse)
def register_page(request: Request) -> HTMLResponse:
    return templates.TemplateResponse(request, "auth/features/register/register.html")
