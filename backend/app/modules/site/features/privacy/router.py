from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse

from app.core.templating import templates
from app.modules.auth.dependencies import CurrentUserOrNoneDep
from app.modules.auth.domain.personal_data_consent import PRIVACY_POLICY_EDITION

# Страницы сайта — не часть API, в документацию их не включаем
router = APIRouter(include_in_schema=False)


# Дата редакции — та же, что записывается в согласие при регистрации
@router.get("/privacy", response_class=HTMLResponse)
async def privacy_page(request: Request, current_user: CurrentUserOrNoneDep) -> HTMLResponse:
    return templates.TemplateResponse(
        request,
        "site/features/privacy/privacy.html",
        {
            "current_user": current_user,
            "policy_edition": PRIVACY_POLICY_EDITION.strftime("%d.%m.%Y"),
        },
    )
