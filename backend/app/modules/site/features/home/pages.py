from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse

from app.core.templating import templates
from app.modules.auth.dependencies import CurrentUserOrNoneDep

# Страницы сайта — не часть API, в документацию их не включаем
router = APIRouter(include_in_schema=False)


@router.get("/", response_class=HTMLResponse)
async def home_page(request: Request, current_user: CurrentUserOrNoneDep) -> HTMLResponse:
    return templates.TemplateResponse(
        request, "site/features/home/home.html", {"current_user": current_user}
    )
