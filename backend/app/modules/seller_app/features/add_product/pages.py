from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.csrf import CsrfTokenInvalid, is_csrf_valid
from app.core.dependencies import SessionDep
from app.core.errors import AppError, ValidationFailed
from app.core.form_values import form_text
from app.core.identifiers import parse_uuid
from app.core.templating import render_form_page
from app.modules.auth.dependencies import SellerDep
from app.modules.auth.domain.user import User
from app.modules.catalog.domain.errors import TradePointNotFound
from app.modules.catalog.domain.product import ProductInput
from app.modules.product_by_photo.dependencies import available_models
from app.modules.product_by_photo.domain.settings import AvailableModels
from app.modules.seller_app.domain.assistance_action import issue_assistance_action
from app.modules.seller_app.features.add_product.service import (
    add_point_product,
    load_add_product_form,
)
from app.modules.seller_app.form_input import (
    photo_field,
    product_form_choices,
    product_input_from_form,
)

TEMPLATE = "seller_app/features/add_product/add_product.html"
NOT_FOUND_TEMPLATE = "seller_app/templates/not_found.html"
ModelsDep = Annotated[AvailableModels, Depends(available_models)]

# Страницы сайта — не часть API, в документацию их не включаем
router = APIRouter(include_in_schema=False)


# Форма товара или объяснение, что точка ещё не одобрена.
# no-store: это страница кабинета
async def _page(
    request: Request,
    session: AsyncSession,
    seller: User,
    available: AvailableModels,
    raw_trade_point_id: str,
    values: ProductInput,
    errors: list[AppError] | None = None,
) -> Response:
    now = datetime.now(UTC)
    try:
        add_form = await load_add_product_form(
            session, seller.id, parse_uuid(raw_trade_point_id),
            assistance_available=available.generation_available and seller.is_email_verified,
            available=available,
            now=now,
        )
    except TradePointNotFound as error:
        response = render_form_page(
            request, NOT_FOUND_TEMPLATE, {"current_user": seller}, [error]
        )
    else:
        response = render_form_page(
            request,
            TEMPLATE,
            {
                "current_user": seller,
                "add_form": add_form,
                "assistance_action": (
                    issue_assistance_action(seller.id, add_form.trade_point_id, now)
                    if add_form.assistance else None
                ),
                "values": values,
                "photo_field": await photo_field(session, seller.id, values.photo_ids, add_form.photo_limits),
                "choices": product_form_choices(),
            },
            errors or [],
        )
    response.headers["Cache-Control"] = "no-store"
    return response


@router.get("/account/points/{trade_point_id}/products/new", response_class=HTMLResponse)
async def add_product_page(
    request: Request, session: SessionDep, seller: SellerDep, available: ModelsDep, trade_point_id: str
) -> Response:
    return await _page(request, session, seller, available, trade_point_id, ProductInput())


@router.post("/account/points/{trade_point_id}/products/new", response_class=HTMLResponse)
async def add_product_form(
    request: Request, session: SessionDep, seller: SellerDep, available: ModelsDep, trade_point_id: str
) -> Response:
    form = await request.form()
    values = product_input_from_form(form)
    if not is_csrf_valid(request, form_text(form, "csrf_token")):
        return await _page(request, session, seller, available, trade_point_id, values, [CsrfTokenInvalid()])
    try:
        product_id = await add_point_product(
            session, seller.id, parse_uuid(trade_point_id), values, datetime.now(UTC)
        )
    except ValidationFailed as failure:
        return await _page(request, session, seller, available, trade_point_id, values, failure.errors)
    except AppError as error:
        return await _page(request, session, seller, available, trade_point_id, values, [error])
    return RedirectResponse(
        f"/account/points/{parse_uuid(trade_point_id)}?notice=product_created#product-{product_id}",
        status_code=303,
    )
