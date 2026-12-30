"""Отдельная выборка для владельца сохранённой точки. Публичный вход её не вызывает."""

import uuid
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import joinedload

from app.modules.catalog.domain.banner_publication import BannerHiddenReason
from app.modules.catalog.domain.moderation import ModerationStatus
from app.modules.catalog.domain.product import Product
from app.modules.catalog.domain.product_category import CategoryOption, ProductCategory
from app.modules.catalog.domain.storefront import (
    main_product_photo_id,
    public_trade_point_condition,
    visible_product_condition,
)
from app.modules.catalog.domain.storefront_banner import (
    StorefrontBanner,
    banner_hidden_reason,
    banner_target,
)
from app.modules.catalog.domain.trade_point import (
    TradePoint,
    find_seller_trade_point,
    is_waiting_for_city,
)
from app.modules.photos.domain.photo import Photo, photo_view
from app.modules.site.domain.storefront import (
    load_storefront_identity,
    product_tile,
    storefront_cover,
    storefront_details,
)
from app.modules.site.features.view_storefront.ordering import (
    StorefrontOrder,
    storefront_order_terms,
)
from app.modules.site.features.view_storefront.service import (
    PORTION_SIZE,
    StorefrontData,
    StorefrontFilters,
    StorefrontProducts,
    VisibleBanner,
)


@dataclass(frozen=True)
class HiddenProduct:
    """Пояснение владельцу даже для старого товара без главной фотографии."""

    id: uuid.UUID
    name: str
    status: ModerationStatus
    is_hidden: bool
    has_photo: bool


@dataclass(frozen=True)
class StorefrontPreview:
    """Служебные пояснения получает только оболочка предпросмотра."""

    data: StorefrontData
    is_public: bool
    point_status: ModerationStatus
    is_waiting_for_city: bool
    banner_hidden_reason: BannerHiddenReason | None
    hidden_products: tuple[HiddenProduct, ...]


async def load_storefront_preview(
    session: AsyncSession, seller_id: uuid.UUID, trade_point_id: uuid.UUID | None, now: datetime
) -> StorefrontPreview:
    """Загрузить сохранённые материалы через find_seller_trade_point с проверкой владельца.

    Чужая точка даёт TradePointNotFound. Своя доступна и до одобрения.
    Обозначить скрытые материалы, исключить действие телефона и запись нажатий.
    Не ослаблять публичные условия параметром сервиса. Только чтение.
    """
    point = await find_seller_trade_point(session, seller_id, trade_point_id, with_details=True)
    details = storefront_details(point)
    is_public = bool(
        await session.scalar(
            select(TradePoint.id).where(TradePoint.id == point.id, public_trade_point_condition())
        )
    )
    banner = await session.scalar(
        select(StorefrontBanner)
        .where(StorefrontBanner.trade_point_id == point.id)
        .options(joinedload(StorefrontBanner.photo))
    )
    offer = None
    reason = None
    if banner:
        reason = await banner_hidden_reason(session, banner, now)
        target = banner_target(banner)
        if target and banner.is_enabled and reason != BannerHiddenReason.WITHDRAWN:
            offer = VisibleBanner(banner.title, photo_view(banner.photo), banner.ends_at, target)
    rows = await session.execute(
        select(Product, Photo, ProductCategory.name, visible_product_condition())
        .join(ProductCategory, ProductCategory.id == Product.category_id)
        .outerjoin(Photo, Photo.id == main_product_photo_id())
        .where(Product.trade_point_id == point.id)
        .order_by(*storefront_order_terms(StorefrontOrder.NEWEST))
        .limit(PORTION_SIZE)
    )
    hidden = []
    tiles = []
    categories = {}
    for product, photo, category, visible in rows:
        if not visible:
            hidden.append(
                HiddenProduct(
                    product.id,
                    product.name,
                    product.moderation_status,
                    product.is_hidden,
                    photo is not None and photo.withdrawn_at is None,
                )
            )
        if photo and photo.withdrawn_at is None:
            tiles.append(product_tile(product, photo_view(photo)))
            categories[product.category_id] = CategoryOption(product.category_id, category)
    data = StorefrontData(
        point=await load_storefront_identity(session, point, now, None),
        details=details,
        cover=storefront_cover(point, details),
        banner=offer,
        products=StorefrontProducts(
            tuple(categories.values()),
            StorefrontFilters("", None, False, StorefrontOrder.NEWEST, 0, PORTION_SIZE),
            tuple(tiles),
            False,
        ),
    )
    return StorefrontPreview(
        data, is_public, point.moderation_status, is_waiting_for_city(point), reason, tuple(hidden)
    )
