"""Редактор условий «Товар по фото». Только администратор, без облачных вызовов."""

from datetime import UTC, datetime, timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from app.core.ai_models import PROVIDER_LABELS
from app.core.csrf import CsrfTokenInvalid, is_csrf_valid
from app.core.dependencies import SessionDep
from app.core.errors import AppError, ValidationFailed
from app.core.form_values import form_text
from app.core.signed_tokens import InvalidSignedToken, read_token, sign_token
from app.core.templating import render_form_page
from app.modules.auth.dependencies import AdminDep
from app.modules.catalog.domain.product import DESCRIPTION_MAX_LENGTH, DESCRIPTION_MIN_LENGTH
from app.modules.management_app.features.configure_product_by_photo.form import (
    read_settings,
    settings_values,
)
from app.modules.management_app.features.configure_product_by_photo.service import (
    SettingsPage,
    SettingsPreview,
    load_settings,
    preview_settings,
    save_settings,
)
from app.modules.product_by_photo.dependencies import available_models
from app.modules.product_by_photo.domain.errors import InvalidSetting, SettingsChanged
from app.modules.product_by_photo.domain.settings import (
    MAX_DAILY_LIMIT,
    MAX_FAILURES,
    MAX_INSTRUCTION_LENGTH,
    MAX_INTERVAL_SECONDS,
    AvailableModels,
    DescriptionStyle,
    Provider,
)
from app.modules.tariffs.domain.tariff import TARIFF_LIMITS

PATH = "/account/catalog/product-by-photo"
TEMPLATE = "management_app/features/configure_product_by_photo/configure_product_by_photo.html"
CONFIRMATION = "product_assistance_settings"
ModelsDep = Annotated[AvailableModels, Depends(available_models)]
router = APIRouter(include_in_schema=False)


def _page(
    request: Request,
    admin: object,
    page: SettingsPage,
    *,
    values: dict[str, str] | None = None,
    errors: list[AppError] | None = None,
    saved: bool = False,
    preview: SettingsPreview | None = None,
    confirmation: str | None = None,
) -> Response:
    current = settings_values(page.settings)
    selected = (values or current)["provider"]
    options = [model for model in page.available.descriptions if model.provider == selected]
    response = render_form_page(
        request,
        TEMPLATE,
        {
            "current_user": admin,
            "page": page,
            "current": current,
            "values": values if values is not None else current,
            "saved": saved,
            "preview": preview,
            "confirmation": confirmation,
            "providers": {**PROVIDER_LABELS, Provider.YANDEX: f"{Provider.YANDEX.label} · Россия"},
            "models": {"": "Выключена", **{m.key: m.label for m in page.available.descriptions}},
            "options": options,
            "max_failures": MAX_FAILURES,
            "max_interval": MAX_INTERVAL_SECONDS,
            "qualities": sorted({
                profile for model in page.available.descriptions for profile in model.profiles
            }),
            "styles": tuple(DescriptionStyle),
            "tariff_limits": TARIFF_LIMITS,
            "daily_max": MAX_DAILY_LIMIT,
            "length_min": DESCRIPTION_MIN_LENGTH,
            "length_max": DESCRIPTION_MAX_LENGTH,
            "instruction_max": MAX_INSTRUCTION_LENGTH,
        },
        errors or [],
    )
    response.headers["Cache-Control"] = "no-store"
    return response


@router.get(PATH, response_class=HTMLResponse)
async def product_by_photo_settings_page(
    request: Request, session: SessionDep, admin: AdminDep, available: ModelsDep,
    notice: str | None = None,
) -> Response:
    """Прочитать текущие условия и сегодняшний расход проекта."""
    page = await load_settings(session, available, datetime.now(UTC))
    return _page(request, admin, page, saved=notice == "saved")


@router.post(PATH, response_class=HTMLResponse)
async def product_by_photo_settings_form(
    request: Request, session: SessionDep, admin: AdminDep, available: ModelsDep
) -> Response:
    """Предпросмотр ничего не пишет. Подтверждение связано с автором и редакцией."""
    now = datetime.now(UTC)
    page = await load_settings(session, available, now)
    values = settings_values(page.settings)
    async with request.form(max_files=0, max_fields=50) as form:
        if not is_csrf_valid(request, form_text(form, "csrf_token")):
            return _page(request, admin, page, errors=[CsrfTokenInvalid()])
        action = form_text(form, "action")
        expected = set(values) if action in ("preview", "provider") else {"confirmation"}
        if (
            action not in ("preview", "provider", "edit", "save")
            or set(form) - expected - {"csrf_token", "action"}
            or len(form.multi_items()) != len(form)
        ):
            return _page(request, admin, page, errors=[InvalidSetting(None, "form")])
        if action in ("preview", "provider"):
            values = {key: form_text(form, key) for key in values}
            if action == "provider":
                options = [m for m in available.descriptions if m.provider == values["provider"]]
                if not options:
                    return _page(request, admin, page, errors=[InvalidSetting("provider", "choice")])
                if values["model"] not in {m.key for m in options}:
                    values.update(model=options[0].key, fallback_model="")
                return _page(request, admin, page, values=values)
        else:
            try:
                fields, _ = read_token(
                    form_text(form, "confirmation"), CONFIRMATION,
                    required=("admin_id", "values"),
                )
                if fields["admin_id"] != str(admin.id):
                    raise InvalidSignedToken()
                values = fields["values"]
            except InvalidSignedToken:
                return _page(request, admin, page, errors=[InvalidSetting(None, "confirmation")])

    try:
        proposed = read_settings(values)
        if proposed.version != page.settings.version:
            raise SettingsChanged()
        if action == "edit":
            return _page(request, admin, page, values=values)
        if action == "preview":
            preview = preview_settings(proposed, available, page.usage)
            values = settings_values(proposed)
            confirmation = sign_token(
                CONFIRMATION, {"admin_id": str(admin.id), "values": values},
                expires_at=now + timedelta(minutes=30),
            )
            return _page(
                request, admin, page, values=values, preview=preview, confirmation=confirmation
            )
        await save_settings(session, proposed, available)
    except ValidationFailed as failure:
        return _page(request, admin, page, values=values, errors=failure.errors)
    except SettingsChanged as conflict:
        # Успели сохранить между чтением страницы и условным UPDATE.
        if values["version"] == str(page.settings.version):
            page = await load_settings(session, available, now)
        return _page(request, admin, page, values=values, errors=[conflict])
    return RedirectResponse(
        f"{PATH}?notice=saved", status_code=303, headers={"Cache-Control": "no-store"}
    )
