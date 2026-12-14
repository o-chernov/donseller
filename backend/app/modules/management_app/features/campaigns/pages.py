from dataclasses import replace

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.csrf import CsrfTokenInvalid, is_csrf_valid
from app.core.dependencies import SessionDep
from app.core.errors import AppError, ValidationFailed
from app.core.form_values import FormValues, form_text
from app.core.identifiers import parse_uuid
from app.core.templating import render_form_page
from app.modules.auth.dependencies import AdminDep
from app.modules.auth.domain.user import User
from app.modules.management_app.features.campaigns.service import (
    CampaignForm,
    create_campaign,
    delete_seller_campaign,
    list_campaign_cards,
    load_campaign_form,
    new_campaign_form,
    update_campaign,
)
from app.modules.seller_campaigns.domain.campaign import CampaignInput
from app.modules.seller_campaigns.domain.errors import CampaignNotFound

LIST_TEMPLATE = "management_app/features/campaigns/campaigns.html"
FORM_TEMPLATE = "management_app/features/campaigns/campaign_form.html"

CAMPAIGN_NOTICES = frozenset({"campaign_created", "campaign_saved", "campaign_deleted"})

# Страницы сайта — не часть API, в документацию их не включаем. Адреса —
# внутри раздела «Города»: роутер подключается раньше страниц города,
# иначе «campaigns» приняли бы за id города
router = APIRouter(include_in_schema=False)


def _no_store(response: Response) -> Response:
    response.headers["Cache-Control"] = "no-store"
    return response


async def _list_page(
    request: Request,
    session: AsyncSession,
    admin: User,
    notice: str | None = None,
    errors: list[AppError] | None = None,
) -> Response:
    return _no_store(
        render_form_page(
            request,
            LIST_TEMPLATE,
            {
                "current_user": admin,
                "cards": await list_campaign_cards(session),
                "notice": notice if notice in CAMPAIGN_NOTICES else None,
            },
            errors or [],
        )
    )


def _form_page(
    request: Request, admin: User, form: CampaignForm, errors: list[AppError] | None = None
) -> Response:
    return _no_store(
        render_form_page(request, FORM_TEMPLATE, {"current_user": admin, "form": form}, errors or [])
    )


def _campaign_input(form: FormValues) -> CampaignInput:
    return CampaignInput(
        title=form_text(form, "title"),
        badge_hint=form_text(form, "badge_hint"),
        extra_benefits=form_text(form, "extra_benefits"),
        award_strategy=form_text(form, "award_strategy"),
        pro_months=form_text(form, "pro_months"),
    )


@router.get("/account/cities/campaigns", response_class=HTMLResponse)
async def campaigns_page(
    request: Request, session: SessionDep, admin: AdminDep, notice: str | None = None
) -> Response:
    return await _list_page(request, session, admin, notice)


@router.get("/account/cities/campaigns/new", response_class=HTMLResponse)
async def new_campaign_page(request: Request, admin: AdminDep) -> Response:
    return _form_page(request, admin, new_campaign_form())


@router.post("/account/cities/campaigns/new", response_class=HTMLResponse)
async def new_campaign_form_submit(
    request: Request, session: SessionDep, admin: AdminDep
) -> Response:
    form = await request.form()
    values = _campaign_input(form)
    page_form = replace(new_campaign_form(), values=values)
    if not is_csrf_valid(request, form_text(form, "csrf_token")):
        return _form_page(request, admin, page_form, [CsrfTokenInvalid()])
    try:
        await create_campaign(session, values)
    except ValidationFailed as failure:
        return _form_page(request, admin, page_form, failure.errors)
    return RedirectResponse("/account/cities/campaigns?notice=campaign_created", status_code=303)


@router.get("/account/cities/campaigns/{campaign_id}", response_class=HTMLResponse)
async def edit_campaign_page(
    request: Request, session: SessionDep, admin: AdminDep, campaign_id: str
) -> Response:
    try:
        form = await load_campaign_form(session, parse_uuid(campaign_id))
    except CampaignNotFound as error:
        return await _list_page(request, session, admin, errors=[error])
    return _form_page(request, admin, form)


@router.post("/account/cities/campaigns/{campaign_id}", response_class=HTMLResponse)
async def edit_campaign_form_submit(
    request: Request, session: SessionDep, admin: AdminDep, campaign_id: str
) -> Response:
    form = await request.form()
    values = _campaign_input(form)
    try:
        page_form = await load_campaign_form(session, parse_uuid(campaign_id))
    except CampaignNotFound as error:
        return await _list_page(request, session, admin, errors=[error])
    page_form = replace(page_form, values=values)
    if not is_csrf_valid(request, form_text(form, "csrf_token")):
        return _form_page(request, admin, page_form, [CsrfTokenInvalid()])
    try:
        await update_campaign(session, parse_uuid(campaign_id), values)
    except ValidationFailed as failure:
        return _form_page(request, admin, page_form, failure.errors)
    except AppError as error:
        return await _list_page(request, session, admin, errors=[error])
    return RedirectResponse("/account/cities/campaigns?notice=campaign_saved", status_code=303)


# Удаление: только после ввода названия. Ошибка — форма акции с текстом
# ошибки над ней
@router.post("/account/cities/campaigns/{campaign_id}/delete", response_class=HTMLResponse)
async def delete_campaign_form(
    request: Request, session: SessionDep, admin: AdminDep, campaign_id: str
) -> Response:
    form = await request.form()
    try:
        page_form = await load_campaign_form(session, parse_uuid(campaign_id))
    except CampaignNotFound:
        # Повтор удаления (двойное нажатие): акции уже нет
        return RedirectResponse("/account/cities/campaigns", status_code=303)
    if not is_csrf_valid(request, form_text(form, "csrf_token")):
        return _form_page(request, admin, page_form, [CsrfTokenInvalid()])
    try:
        await delete_seller_campaign(
            session, parse_uuid(campaign_id), form_text(form, "confirm_title"), form_text(form, "note")
        )
    except ValidationFailed as failure:
        return _form_page(request, admin, page_form, failure.errors)
    except AppError as error:
        return _form_page(request, admin, page_form, [error])
    return RedirectResponse("/account/cities/campaigns?notice=campaign_deleted", status_code=303)
