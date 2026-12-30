"""Публичная витрина. Только чтение, без записи статистики и загрузки данных кабинета."""

import uuid
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import joinedload

from app.core.identifiers import parse_uuid
from app.core.local_time import DISPLAY_TIMEZONE
from app.core.show_more import normalize_shown
from app.core.text_input import clean_single_line, search_key
from app.modules.catalog.domain.banner_publication import BannerTarget
from app.modules.catalog.domain.product import Product
from app.modules.catalog.domain.product_category import CategoryOption, ProductCategory
from app.modules.catalog.domain.storefront import (
    find_public_trade_point,
    in_stock_condition,
    main_product_photo_id,
    storefront_product_condition,
)
from app.modules.catalog.domain.storefront_banner import (
    StorefrontBanner,
    banner_hidden_reason,
    banner_target,
)
from app.modules.photos.domain.photo import Photo, PhotoView, photo_view
from app.modules.site.domain.storefront import (
    ProductTile,
    StorefrontDetails,
    StorefrontIdentity,
    load_public_identity,
    product_tile,
    storefront_cover,
    storefront_details,
)
from app.modules.site.features.view_storefront.ordering import (
    STOREFRONT_ORDERINGS,
    StorefrontOrder,
    storefront_order_terms,
)

PORTION_SIZE = 24
MAX_SHOWN = 5 * PORTION_SIZE


@dataclass(frozen=True)
class StorefrontFilters:
    """Проверенное состояние списка. offset позволяет перейти за предел одной выдачи."""

    search: str
    category_id: uuid.UUID | None
    in_stock_only: bool
    order: StorefrontOrder
    offset: int
    shown: int


def parse_storefront_filters(
    *,
    search: str | None,
    category: str | None,
    in_stock: str | None,
    order: str | None,
    offset: str | None,
    shown: str | None,
) -> StorefrontFilters:
    """Очистить и ограничить ввод. Неизвестный порядок заменить новизной.

    Ограничить размер публичной порции отдельно от общего normalize_shown.
    Не принимать адрес возврата. Та же функция читает состояние списка у товара.
    """
    try:
        sort = StorefrontOrder(order or StorefrontOrder.NEWEST)
    except ValueError:
        sort = StorefrontOrder.NEWEST
    try:
        start = int(offset or "0")
    except ValueError:
        start = 0
    return StorefrontFilters(
        search=clean_single_line(search or "")[:100],
        category_id=parse_uuid(category),
        in_stock_only=in_stock == "1",
        order=sort,
        offset=start if 0 <= start <= 2_147_483_647 else 0,
        shown=min(normalize_shown(shown, PORTION_SIZE), MAX_SHOWN),
    )


@dataclass(frozen=True)
class VisibleBanner:
    """Только разрешённая к показу афиша с разрешённой целью внутри точки."""

    title: str
    photo: PhotoView
    ends_at: datetime
    target: BannerTarget

    @property
    def last_day(self) -> date:
        return self.ends_at.astimezone(DISPLAY_TIMEZONE).date() - timedelta(days=1)


@dataclass(frozen=True)
class StorefrontProducts:
    # Категории до фильтров. Пустой набор отличает магазин без товаров от пустого поиска.
    categories: tuple[CategoryOption, ...]
    filters: StorefrontFilters
    items: tuple[ProductTile, ...]
    has_more: bool

    @property
    def available_orders(self) -> tuple[StorefrontOrder, ...]:
        return tuple(STOREFRONT_ORDERINGS)


@dataclass(frozen=True)
class StorefrontData:
    point: StorefrontIdentity
    details: StorefrontDetails
    cover: PhotoView | None
    banner: VisibleBanner | None
    products: StorefrontProducts


async def _load_products(
    session: AsyncSession,
    trade_point_id: uuid.UUID,
    filters: StorefrontFilters,
) -> StorefrontProducts:
    """Ограничить выборку через storefront_product_condition до фильтров.

    Категории брать по доступным товарам. Для названия использовать search_key
    и autoescape. Порядок в SQL задаёт storefront_order_terms.
    Затем ограничить порцию с одной дополнительной строкой для has_more.
    Выбрать главные фото без запросов по одному на товар. Без commit.
    """
    available = storefront_product_condition(trade_point_id)
    categories = await session.execute(
        select(ProductCategory.id, ProductCategory.name)
        .where(select(Product.id).where(Product.category_id == ProductCategory.id, available).exists())
        .order_by(ProductCategory.position, ProductCategory.id)
    )
    statement = select(Product, Photo).join(Photo, Photo.id == main_product_photo_id()).where(available)
    if filters.search:
        statement = statement.where(
            Product.search_key.contains(search_key(filters.search), autoescape=True)
        )
    if filters.category_id is not None:
        statement = statement.where(Product.category_id == filters.category_id)
    if filters.in_stock_only:
        statement = statement.where(in_stock_condition())
    shown = min(filters.shown, MAX_SHOWN)
    rows = (
        await session.execute(
            statement.order_by(*storefront_order_terms(filters.order))
            .offset(filters.offset)
            .limit(shown + 1)
        )
    ).all()
    return StorefrontProducts(
        categories=tuple(CategoryOption(id_, name) for id_, name in categories),
        filters=filters,
        items=tuple(product_tile(product, photo_view(photo, public=True)) for product, photo in rows[:shown]),
        has_more=len(rows) > shown,
    )


async def _load_visible_banner(
    session: AsyncSession, trade_point_id: uuid.UUID, now: datetime
) -> VisibleBanner | None:
    """Исключить недоступную афишу через banner_hidden_reason до сборки данных."""
    banner = await session.scalar(
        select(StorefrontBanner)
        .where(StorefrontBanner.trade_point_id == trade_point_id)
        .options(joinedload(StorefrontBanner.photo))
    )
    if banner is None or await banner_hidden_reason(session, banner, now) is not None:
        return None
    target = banner_target(banner)
    if target is None:
        return None
    return VisibleBanner(banner.title, photo_view(banner.photo, public=True), banner.ends_at, target)


async def load_storefront(
    session: AsyncSession, raw_slug: str, filters: StorefrontFilters, now: datetime
) -> StorefrontData:
    """Открыть доступную точку по slug или поднять TradePointNotFound.

    Без привилегий владельца и администратора. Использовать find_public_trade_point,
    один момент UTC, часы, значки, подтверждённую версию контакта, доступные блоки
    и STOREFRONT_ORDERINGS[filters.order]. Нет товаров — вернуть пустую выдачу.
    Обложка по умолчанию берётся из галереи. Скрытие обложки сохраняет галерею.
    """
    point = await find_public_trade_point(session, raw_slug, with_details=True)
    details = storefront_details(point, public_photos=True)
    return StorefrontData(
        point=await load_public_identity(session, point, now),
        details=details,
        cover=storefront_cover(point, details),
        banner=await _load_visible_banner(session, point.id, now),
        products=await _load_products(session, point.id, filters),
    )
