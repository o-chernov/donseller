from datetime import UTC, datetime

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.csrf import CsrfTokenInvalid, is_csrf_valid
from app.core.dependencies import SessionDep
from app.core.errors import AppError, ValidationFailed
from app.core.form_values import form_text
from app.core.templating import render_form_page
from app.modules.auth.dependencies import SellerDep
from app.modules.auth.domain.user import User
from app.modules.catalog.domain.trade_point import TradePointInput
from app.modules.seller_app.features.create_trade_point.service import (
    create_trade_point,
    find_form_photo_limits,
    find_opening_state,
    list_form_categories,
    list_form_cities,
    new_trade_point_input,
)
from app.modules.seller_app.form_input import (
    avatar_field,
    photo_field,
    trade_point_form_choices,
    trade_point_input_from_form,
)

TEMPLATE = "seller_app/features/create_trade_point/create_trade_point.html"

# Страницы сайта — не часть API, в документацию их не включаем
router = APIRouter(include_in_schema=False)


# Форма новой точки или объяснение, почему открыть её нельзя (email
# не подтверждён, предел тарифа). no-store: это страница кабинета
async def _page(
    request: Request,
    session: AsyncSession,
    seller: User,
    values: TradePointInput,
    errors: list[AppError] | None = None,
) -> Response:
    response = render_form_page(
        request,
        TEMPLATE,
        {
            "current_user": seller,
            "state": await find_opening_state(session, seller.id),
            "values": values,
            "avatar_field": await avatar_field(session, seller.id, values.avatar_photo_id),
            "photo_field": await photo_field(
                session, seller.id, values.photo_ids, await find_form_photo_limits(session, seller.id)
            ),
            "cities": await list_form_cities(session),
            "categories": await list_form_categories(session),
            "choices": trade_point_form_choices(),
        },
        errors or [],
    )
    response.headers["Cache-Control"] = "no-store"
    return response


@router.get("/account/points/new", response_class=HTMLResponse)
async def create_trade_point_page(request: Request, session: SessionDep, seller: SellerDep) -> Response:
    return await _page(
        request, session, seller, new_trade_point_input(await list_form_cities(session))
    )


# Поля формы читаем сами (их больше двадцати: часы по дням), проверяет их
# сервис. При ошибке введённое возвращается в форму
@router.post("/account/points/new", response_class=HTMLResponse)
async def create_trade_point_form(request: Request, session: SessionDep, seller: SellerDep) -> Response:
    form = await request.form()
    values = trade_point_input_from_form(form)
    if not is_csrf_valid(request, form_text(form, "csrf_token")):
        return await _page(request, session, seller, values, [CsrfTokenInvalid()])
    try:
        trade_point_id = await create_trade_point(session, seller.id, values, datetime.now(UTC))
    except ValidationFailed as failure:
        return await _page(request, session, seller, values, failure.errors)
    except AppError as error:
        return await _page(request, session, seller, values, [error])
    return RedirectResponse(
        f"/account/points/{trade_point_id}?notice=trade_point_created", status_code=303
    )
