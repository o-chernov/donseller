from datetime import datetime

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, Response

from app.core.dependencies import SessionDep
from app.core.settings import settings
from app.core.templating import DISPLAY_TIMEZONE, templates
from app.modules.auth.dependencies import CurrentUserOrNoneDep
from app.modules.auth.domain.user import UserRole, is_user_blocked
from app.modules.cities.domain.errors import CityNotFound
from app.modules.site.features.city_landing.service import load_city_landing
from app.modules.site.features.view_storefront.pages import storefront_page

TEMPLATE = "site/features/city_landing/city_landing.html"
NOT_FOUND_TEMPLATE = "site/templates/not_found_page.html"

# Страницы сайта — не часть API, в документацию их не включаем.
# Маршрут ловит любое слово на корне сайта, поэтому в main.py подключается
# последним: разделы сайта и /health срабатывают раньше. Резерв адресов для
# ссылок на точки сверяет тест. Порядок поиска:
# сначала ищется город, потом точка
router = APIRouter(include_in_schema=False)


@router.get("/{slug}", response_class=HTMLResponse)
async def city_landing_page(
    request: Request, session: SessionDep, current_user: CurrentUserOrNoneDep, slug: str
) -> Response:
    viewer_is_admin = (
        current_user is not None
        and current_user.role == UserRole.ADMIN
        and not is_user_blocked(current_user)
    )
    headers = {"Cache-Control": "private, no-store"}
    try:
        landing = await load_city_landing(
            session, slug, datetime.now(DISPLAY_TIMEZONE).date(), viewer_is_admin=viewer_is_admin
        )
        if landing is None:
            return await storefront_page(request, session, current_user, slug)
    except CityNotFound:
        return templates.TemplateResponse(
            request, NOT_FOUND_TEMPLATE, {"current_user": current_user}, status_code=404, headers=headers
        )
    return templates.TemplateResponse(
        request,
        TEMPLATE,
        {
            "current_user": current_user,
            "landing": landing,
            # Главный адрес: с заглавной буквой в адресе страница та же
            "canonical_url": f"{settings.FRONTEND_URL}/{landing.slug}",
        },
        headers=headers,
    )
