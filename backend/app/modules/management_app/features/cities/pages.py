import uuid
from collections.abc import Awaitable, Callable
from dataclasses import replace
from datetime import UTC, datetime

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
from app.modules.catalog.domain.product_category import list_category_options
from app.modules.cities.domain.city_details import CityDetailsInput
from app.modules.cities.domain.errors import CityNotFound
from app.modules.management_app.features.cities.service import (
    change_campaign_pause_note,
    change_city_stage,
    connect_campaign,
    continue_campaign,
    finish_campaign,
    list_city_rows,
    load_city_page,
    pause_campaign,
    remove_campaign_from_city,
    save_city_details,
    save_run_places,
    start_campaign,
)

LIST_TEMPLATE = "management_app/features/cities/cities.html"
CITY_TEMPLATE = "management_app/features/cities/city.html"

# Уведомления страницы города (?notice=…): текст по коду — в шаблоне,
# неизвестные коды не показываем
CITY_NOTICES = frozenset(
    {
        "stage_changed",
        "details_saved",
        "campaign_connected",
        "places_saved",
        "campaign_started",
        "campaign_paused",
        "pause_note_saved",
        "campaign_continued",
        "campaign_finished",
        "campaign_removed",
    }
)

# Страницы сайта — не часть API, в документацию их не включаем
router = APIRouter(include_in_schema=False)


# no-store и noindex: раздел видят только админы
def _no_store(response: Response) -> Response:
    response.headers["Cache-Control"] = "no-store"
    return response


@router.get("/account/cities", response_class=HTMLResponse)
async def cities_page(request: Request, session: SessionDep, admin: AdminDep) -> Response:
    return _no_store(
        render_form_page(
            request, LIST_TEMPLATE, {"current_user": admin, "rows": await list_city_rows(session)}
        )
    )


# Страница города. При ошибке действия — та же страница с текстом ошибки;
# details — введённые дата и ссылки, чтобы не набирать их заново
async def _city_page(
    request: Request,
    session: AsyncSession,
    admin: User,
    raw_city_id: str,
    notice: str | None = None,
    errors: list[AppError] | None = None,
    details: CityDetailsInput | None = None,
) -> Response:
    try:
        page = await load_city_page(session, parse_uuid(raw_city_id))
    except CityNotFound as error:
        return _no_store(
            render_form_page(
                request,
                LIST_TEMPLATE,
                {"current_user": admin, "rows": await list_city_rows(session)},
                [error],
            )
        )
    if details is not None:
        page = replace(page, details=details)
    return _no_store(
        render_form_page(
            request,
            CITY_TEMPLATE,
            {
                "current_user": admin,
                "page": page,
                "notice": notice if notice in CITY_NOTICES else None,
            },
            errors or [],
        )
    )


@router.get("/account/cities/{city_id}", response_class=HTMLResponse)
async def city_page(
    request: Request,
    session: SessionDep,
    admin: AdminDep,
    city_id: str,
    notice: str | None = None,
) -> Response:
    return await _city_page(request, session, admin, city_id, notice)


# Действие на странице города: CSRF, само действие, затем — та же страница
# с уведомлением (и прокруткой к акции). Ошибка — страница с её текстом
async def _act(
    request: Request,
    session: AsyncSession,
    admin: User,
    raw_city_id: str,
    form: FormValues,
    notice: str,
    act: Callable[[], Awaitable[None]],
    anchor: str | None = None,
    details: CityDetailsInput | None = None,
) -> Response:
    if not is_csrf_valid(request, form_text(form, "csrf_token")):
        return await _city_page(request, session, admin, raw_city_id, errors=[CsrfTokenInvalid()])
    try:
        await act()
    except ValidationFailed as failure:
        return await _city_page(
            request, session, admin, raw_city_id, errors=failure.errors, details=details
        )
    except AppError as error:
        return await _city_page(request, session, admin, raw_city_id, errors=[error], details=details)
    fragment = f"#{anchor}" if anchor else ""
    return RedirectResponse(
        f"/account/cities/{parse_uuid(raw_city_id)}?notice={notice}{fragment}", status_code=303
    )


@router.post("/account/cities/{city_id}/stage", response_class=HTMLResponse)
async def stage_form(
    request: Request, session: SessionDep, admin: AdminDep, city_id: str
) -> Response:
    form = await request.form()
    return await _act(
        request,
        session,
        admin,
        city_id,
        form,
        "stage_changed",
        lambda: change_city_stage(session, parse_uuid(city_id), form_text(form, "stage")),
    )


@router.post("/account/cities/{city_id}/details", response_class=HTMLResponse)
async def details_form(
    request: Request, session: SessionDep, admin: AdminDep, city_id: str
) -> Response:
    form = await request.form()
    details = CityDetailsInput(
        opening_date=form_text(form, "opening_date"),
        vk_url=form_text(form, "vk_url"),
        max_url=form_text(form, "max_url"),
    )
    return await _act(
        request,
        session,
        admin,
        city_id,
        form,
        "details_saved",
        lambda: save_city_details(session, parse_uuid(city_id), details),
        details=details,
    )


# Поля мест: places_any — «любое направление», places_<id категории> — направления
async def _raw_places(session: AsyncSession, form: FormValues) -> dict[uuid.UUID | None, str]:
    raw_places: dict[uuid.UUID | None, str] = {None: form_text(form, "places_any")}
    for category in await list_category_options(session):
        raw_places[category.id] = form_text(form, f"places_{category.id}")
    return raw_places


@router.post("/account/cities/{city_id}/campaigns", response_class=HTMLResponse)
async def connect_campaign_form(
    request: Request, session: SessionDep, admin: AdminDep, city_id: str
) -> Response:
    form = await request.form()
    raw_places = await _raw_places(session, form)
    return await _act(
        request,
        session,
        admin,
        city_id,
        form,
        "campaign_connected",
        lambda: connect_campaign(
            session, parse_uuid(city_id), parse_uuid(form_text(form, "campaign_id")), raw_places
        ),
        anchor="campaigns-title",
    )


@router.post("/account/cities/{city_id}/campaigns/{run_id}/places", response_class=HTMLResponse)
async def places_form(
    request: Request, session: SessionDep, admin: AdminDep, city_id: str, run_id: str
) -> Response:
    form = await request.form()
    raw_places = await _raw_places(session, form)
    return await _act(
        request,
        session,
        admin,
        city_id,
        form,
        "places_saved",
        lambda: save_run_places(session, parse_uuid(city_id), parse_uuid(run_id), raw_places),
        anchor=f"run-{parse_uuid(run_id)}",
    )


@router.post("/account/cities/{city_id}/campaigns/{run_id}/start", response_class=HTMLResponse)
async def start_form(
    request: Request, session: SessionDep, admin: AdminDep, city_id: str, run_id: str
) -> Response:
    form = await request.form()
    return await _act(
        request,
        session,
        admin,
        city_id,
        form,
        "campaign_started",
        lambda: start_campaign(
            session, parse_uuid(city_id), parse_uuid(run_id), datetime.now(UTC)
        ),
        anchor=f"run-{parse_uuid(run_id)}",
    )


@router.post("/account/cities/{city_id}/campaigns/{run_id}/pause", response_class=HTMLResponse)
async def pause_form(
    request: Request, session: SessionDep, admin: AdminDep, city_id: str, run_id: str
) -> Response:
    form = await request.form()
    return await _act(
        request,
        session,
        admin,
        city_id,
        form,
        "campaign_paused",
        lambda: pause_campaign(
            session,
            parse_uuid(city_id),
            parse_uuid(run_id),
            form_text(form, "note"),
            datetime.now(UTC),
        ),
        anchor=f"run-{parse_uuid(run_id)}",
    )


@router.post("/account/cities/{city_id}/campaigns/{run_id}/pause-note", response_class=HTMLResponse)
async def pause_note_form(
    request: Request, session: SessionDep, admin: AdminDep, city_id: str, run_id: str
) -> Response:
    form = await request.form()
    return await _act(
        request,
        session,
        admin,
        city_id,
        form,
        "pause_note_saved",
        lambda: change_campaign_pause_note(
            session, parse_uuid(city_id), parse_uuid(run_id), form_text(form, "note")
        ),
        anchor=f"run-{parse_uuid(run_id)}",
    )


@router.post("/account/cities/{city_id}/campaigns/{run_id}/continue", response_class=HTMLResponse)
async def continue_form(
    request: Request, session: SessionDep, admin: AdminDep, city_id: str, run_id: str
) -> Response:
    form = await request.form()
    return await _act(
        request,
        session,
        admin,
        city_id,
        form,
        "campaign_continued",
        lambda: continue_campaign(session, parse_uuid(city_id), parse_uuid(run_id)),
        anchor=f"run-{parse_uuid(run_id)}",
    )


@router.post("/account/cities/{city_id}/campaigns/{run_id}/finish", response_class=HTMLResponse)
async def finish_form(
    request: Request, session: SessionDep, admin: AdminDep, city_id: str, run_id: str
) -> Response:
    form = await request.form()
    return await _act(
        request,
        session,
        admin,
        city_id,
        form,
        "campaign_finished",
        lambda: finish_campaign(
            session, parse_uuid(city_id), parse_uuid(run_id), datetime.now(UTC)
        ),
        anchor=f"run-{parse_uuid(run_id)}",
    )


@router.post("/account/cities/{city_id}/campaigns/{run_id}/remove", response_class=HTMLResponse)
async def remove_form(
    request: Request, session: SessionDep, admin: AdminDep, city_id: str, run_id: str
) -> Response:
    form = await request.form()
    return await _act(
        request,
        session,
        admin,
        city_id,
        form,
        "campaign_removed",
        lambda: remove_campaign_from_city(session, parse_uuid(city_id), parse_uuid(run_id)),
        anchor="campaigns-title",
    )
