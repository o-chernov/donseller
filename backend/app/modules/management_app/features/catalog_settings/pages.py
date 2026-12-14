import uuid
from dataclasses import replace

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from app.core.csrf import CsrfTokenInvalid, is_csrf_valid
from app.core.dependencies import SessionDep
from app.core.errors import AppError, ValidationFailed
from app.core.form_values import form_text
from app.core.templating import render_form_page
from app.modules.auth.dependencies import AdminDep
from app.modules.management_app.features.catalog_settings.service import (
    CatalogSettingsPage,
    load_catalog_settings,
    save_activity_thresholds,
)

TEMPLATE = "management_app/features/catalog_settings/catalog_settings.html"

# Страницы сайта — не часть API, в документацию их не включаем
router = APIRouter(include_in_schema=False)


def _page(
    request: Request,
    admin: object,
    page: CatalogSettingsPage,
    notice: str | None = None,
    errors: list[AppError] | None = None,
) -> Response:
    response = render_form_page(
        request,
        TEMPLATE,
        {
            "current_user": admin,
            "page": page,
            "notice": notice if notice == "thresholds_saved" else None,
        },
        errors or [],
    )
    response.headers["Cache-Control"] = "no-store"
    return response


@router.get("/account/catalog", response_class=HTMLResponse)
async def catalog_settings_page(
    request: Request, session: SessionDep, admin: AdminDep, notice: str | None = None
) -> Response:
    return _page(request, admin, await load_catalog_settings(session), notice)


# Поля порогов: threshold_<id категории>. При ошибке введённое возвращается
# в форму
@router.post("/account/catalog", response_class=HTMLResponse)
async def catalog_settings_form(request: Request, session: SessionDep, admin: AdminDep) -> Response:
    form = await request.form()
    page = await load_catalog_settings(session)
    raw_thresholds: dict[uuid.UUID, str] = {
        category.id: form_text(form, f"threshold_{category.id}") for category in page.thresholds
    }
    if not is_csrf_valid(request, form_text(form, "csrf_token")):
        return _page(request, admin, replace(page, values=raw_thresholds), errors=[CsrfTokenInvalid()])
    try:
        await save_activity_thresholds(session, raw_thresholds)
    except ValidationFailed as failure:
        return _page(request, admin, replace(page, values=raw_thresholds), errors=failure.errors)
    return RedirectResponse("/account/catalog?notice=thresholds_saved", status_code=303)
