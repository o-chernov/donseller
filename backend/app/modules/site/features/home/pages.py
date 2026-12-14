from datetime import datetime

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from app.core.dependencies import SessionDep
from app.core.templating import DISPLAY_TIMEZONE, templates
from app.modules.auth.dependencies import CurrentUserOrNoneDep
from app.modules.site.features.home.service import list_home_cities

# Страницы сайта — не часть API, в документацию их не включаем
router = APIRouter(include_in_schema=False)


# Один подключённый город — сразу на его лендинг (302: город может смениться),
# несколько — список, ни одного — главная как раньше
@router.get("/", response_class=HTMLResponse)
async def home_page(
    request: Request, session: SessionDep, current_user: CurrentUserOrNoneDep
) -> Response:
    cities = await list_home_cities(session, datetime.now(DISPLAY_TIMEZONE).date())
    if len(cities) == 1:
        return RedirectResponse(f"/{cities[0].slug}", status_code=302)
    return templates.TemplateResponse(
        request, "site/features/home/home.html", {"current_user": current_user, "cities": cities}
    )
