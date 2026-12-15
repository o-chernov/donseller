"""Вход из city_landing.pages. Второй маршрут GET /{slug} не регистрировать."""

import uuid
from dataclasses import replace
from datetime import UTC, datetime
from urllib.parse import urlencode, urljoin

from fastapi import Request
from fastapi.responses import Response

from app.core.dependencies import SessionDep
from app.core.settings import settings
from app.core.templating import templates
from app.modules.auth.dependencies import CurrentUserOrNoneDep
from app.modules.catalog.dependencies import storefront_url
from app.modules.catalog.domain.errors import TradePointNotFound
from app.modules.photos.domain.photo import PhotoView
from app.modules.site.features.reveal_phone.pages import issue_phone_action
from app.modules.site.features.view_storefront import layout
from app.modules.site.features.view_storefront.ordering import StorefrontOrder
from app.modules.site.features.view_storefront.service import (
    MAX_SHOWN,
    PORTION_SIZE,
    StorefrontFilters,
    StorefrontProducts,
    load_storefront,
    parse_storefront_filters,
)


def not_found(request: Request, current_user: CurrentUserOrNoneDep) -> Response:
    return templates.TemplateResponse(
        request,
        "site/templates/not_found_page.html",
        {"current_user": current_user},
        status_code=404,
        headers={"Cache-Control": "private, no-store"},
    )


def sharing_image_url(image: PhotoView | None) -> str | None:
    """Сохранить абсолютный адрес хранилища или дополнить локальный адрес фото."""
    return urljoin(settings.FRONTEND_URL, image.large_url) if image else None


def address_link(city: str, address: str | None) -> str | None:
    if not address:
        return None
    return "https://yandex.ru/maps/?" + urlencode({"text": f"{city}, {address}"})


def read_filters(request: Request) -> StorefrontFilters:
    query = request.query_params
    return parse_storefront_filters(
        search=query.get("q"),
        category=query.get("category"),
        order=query.get("order"),
        in_stock=query.get("stock"),
        offset=query.get("offset"),
        shown=query.get("shown"),
    )


def filters_query(filters: StorefrontFilters) -> str:
    params = {}
    if filters.search:
        params["q"] = filters.search
    if filters.category_id:
        params["category"] = str(filters.category_id)
    if filters.in_stock_only:
        params["stock"] = "1"
    if filters.order != StorefrontOrder.NEWEST:
        params["order"] = filters.order.value
    if filters.offset:
        params["offset"] = str(filters.offset)
    if filters.shown != PORTION_SIZE:
        params["shown"] = str(filters.shown)
    return "?" + urlencode(params) if params else ""


def list_links(slug: str, products: StorefrontProducts) -> dict[str, object]:
    filters = products.filters
    first = replace(filters, shown=PORTION_SIZE, offset=0)
    more = None
    if products.has_more:
        if filters.shown < MAX_SHOWN:
            expanded = replace(filters, shown=filters.shown + PORTION_SIZE)
            more = storefront_list_path(slug, expanded) + f"#product-{products.items[-1].id}"
        else:
            more = (
                storefront_list_path(slug, replace(first, offset=filters.offset + MAX_SHOWN))
                + "#catalog"
            )
    previous = None
    if filters.offset:
        previous = (
            storefront_list_path(
                slug, replace(filters, shown=MAX_SHOWN, offset=max(0, filters.offset - MAX_SHOWN))
            )
            + "#catalog"
        )
    return {
        "more": more,
        "previous": previous,
        "product_query": filters_query(filters),
        "category_links": {
            category: storefront_list_path(slug, replace(first, category_id=category)) + "#catalog"
            for category in (None, *(item.id for item in products.categories))
        },
        "stock_link": storefront_list_path(slug, replace(first, in_stock_only=not filters.in_stock_only))
        + "#catalog",
    }


def storefront_list_path(
    slug: str, filters: StorefrontFilters, *, anchor_product_id: uuid.UUID | None = None
) -> str:
    """Собрать внутренний путь по slug, разрешённым параметрам и якорю товара.

    Сохранять показанную порцию, поиск, сортировку и фильтры. При прямом
    открытии товара возвращать к магазину. Внешний next не принимать.
    """
    query = filters_query(filters)
    return f"/{slug}{query}" + (f"#product-{anchor_product_id}" if anchor_product_id else "")


async def storefront_page(
    request: Request, session: SessionDep, current_user: CurrentUserOrNoneDep, slug: str
) -> Response:
    """Вызывать только если города нет. CityNotFound завершает запрос общей 404.

    Взять один now UTC, разобрать фильтры, вызвать load_storefront и передать
    результат STOREFRONT_LAYOUT.compose. Готовить только разрешённые действия,
    canonical через storefront_url. TradePointNotFound даёт ту же страницу 404.
    Ответ private, no-store. Параметр preview не меняет публичный доступ.
    """
    now = datetime.now(UTC)
    try:
        data = await load_storefront(session, slug, read_filters(request), now)
    except TradePointNotFound:
        return not_found(request, current_user)
    point = data.point
    return templates.TemplateResponse(
        request,
        "site/features/view_storefront/storefront.html",
        {
            "current_user": current_user,
            "data": data,
            "composition": layout.STOREFRONT_LAYOUT.compose(data),
            "canonical_url": storefront_url(point.slug),
            "sharing_image": sharing_image_url(data.cover or point.avatar),
            "map_url": address_link(point.city_name, point.address),
            "preview": None,
            "phone_action": issue_phone_action(point.id, point.phone_revision, None, now)
            if point.phone_revision
            else None,
            **list_links(point.slug, data.products),
        },
        headers={"Cache-Control": "private, no-store"},
    )
