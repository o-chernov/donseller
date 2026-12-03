from typing import Annotated

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.csrf import CsrfTokenInvalid, is_csrf_valid
from app.core.dependencies import SessionDep
from app.core.errors import AppError, ValidationFailed
from app.core.identifiers import parse_uuid
from app.core.show_more import normalize_shown
from app.core.templating import render_form_page
from app.modules.auth.dependencies import AdminDep
from app.modules.auth.domain.user import User
from app.modules.management_app.domain.errors import UserNotFound
from app.modules.management_app.domain.user_block import BLOCK_COMMENT_MAX_LENGTH, BlockReason
from app.modules.management_app.features.users.service import (
    USERS_PORTION_SIZE,
    block_user,
    list_latest_users,
    unblock_user,
)

TEMPLATE = "management_app/features/users/users.html"

# Страницы сайта — не часть API, в документацию их не включаем
router = APIRouter(include_in_schema=False)


# Список пользователей с ошибками действия или без. Уведомление (?notice=…)
# шаблон показывает только по известному коду, остальные просто не видны.
# no-store и noindex: список видят только админы
async def _users_page(
    request: Request,
    session: AsyncSession,
    admin: User,
    shown: int,
    notice: str | None = None,
    errors: list[AppError] | None = None,
) -> Response:
    response = render_form_page(
        request,
        TEMPLATE,
        {
            "current_user": admin,
            "users_list": await list_latest_users(session, shown),
            "shown": shown,
            "portion_size": USERS_PORTION_SIZE,
            "block_reasons": list(BlockReason),
            "comment_max_length": BLOCK_COMMENT_MAX_LENGTH,
            "notice": notice,
        },
        errors or [],
    )
    response.headers["Cache-Control"] = "no-store"
    return response


@router.get("/account/users", response_class=HTMLResponse)
async def users_page(
    request: Request,
    session: SessionDep,
    admin: AdminDep,
    shown: str | None = None,
    notice: str | None = None,
) -> Response:
    return await _users_page(
        request, session, admin, normalize_shown(shown, USERS_PORTION_SIZE), notice
    )


# Заблокировать. После действия — тот же список той же длины с уведомлением.
# Id из адреса разбираем сами: кривой id — «Пользователь не найден», а не
# JSON 422 с введённым значением
@router.post("/account/users/{user_id}/block", response_class=HTMLResponse)
async def block_user_form(
    request: Request,
    session: SessionDep,
    admin: AdminDep,
    user_id: str,
    reason: Annotated[str, Form()] = "",
    comment: Annotated[str, Form()] = "",
    shown: Annotated[str, Form()] = "",
    csrf_token: Annotated[str, Form()] = "",
) -> Response:
    shown_count = normalize_shown(shown, USERS_PORTION_SIZE)
    if not is_csrf_valid(request, csrf_token):
        return await _users_page(
            request, session, admin, shown_count, errors=[CsrfTokenInvalid()]
        )
    user_uuid = parse_uuid(user_id)
    if user_uuid is None:
        return await _users_page(request, session, admin, shown_count, errors=[UserNotFound()])
    try:
        await block_user(session, admin, user_uuid, reason, comment)
    except ValidationFailed as failure:
        return await _users_page(request, session, admin, shown_count, errors=failure.errors)
    except AppError as error:
        return await _users_page(request, session, admin, shown_count, errors=[error])
    return RedirectResponse(
        f"/account/users?shown={shown_count}&notice=user_blocked", status_code=303
    )


@router.post("/account/users/{user_id}/unblock", response_class=HTMLResponse)
async def unblock_user_form(
    request: Request,
    session: SessionDep,
    admin: AdminDep,
    user_id: str,
    shown: Annotated[str, Form()] = "",
    csrf_token: Annotated[str, Form()] = "",
) -> Response:
    shown_count = normalize_shown(shown, USERS_PORTION_SIZE)
    if not is_csrf_valid(request, csrf_token):
        return await _users_page(
            request, session, admin, shown_count, errors=[CsrfTokenInvalid()]
        )
    user_uuid = parse_uuid(user_id)
    if user_uuid is None:
        return await _users_page(request, session, admin, shown_count, errors=[UserNotFound()])
    try:
        await unblock_user(session, admin, user_uuid)
    except AppError as error:
        return await _users_page(request, session, admin, shown_count, errors=[error])
    return RedirectResponse(
        f"/account/users?shown={shown_count}&notice=user_unblocked", status_code=303
    )
