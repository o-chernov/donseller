"""Карточка товара по прямой ссылке. Только чтение."""

import uuid
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import joinedload

from app.modules.catalog.domain.errors import ProductNotFound
from app.modules.catalog.domain.item_condition import ItemCondition
from app.modules.catalog.domain.product import Product
from app.modules.catalog.domain.product_category import ProductCategory
from app.modules.catalog.domain.product_photo import ProductPhoto
from app.modules.catalog.domain.storefront import (
    find_public_trade_point,
    storefront_product_condition,
)
from app.modules.photos.domain.photo import PhotoView, photo_view
from app.modules.site.domain.storefront import (
    ProductTile,
    StorefrontIdentity,
    load_public_identity,
    product_tile,
)


@dataclass(frozen=True)
class ProductPage:
    point: StorefrontIdentity
    product: ProductTile
    photos: tuple[PhotoView, ...]
    category_name: str
    description: str | None
    brand: str | None
    origin: str | None
    condition: ItemCondition
    has_marking_code: bool


async def load_product_page(
    session: AsyncSession, raw_slug: str, product_id: uuid.UUID | None, now: datetime
) -> ProductPage:
    """Проверить точку и storefront_product_condition для её id до загрузки галереи.

    Недоступность точки, чужой или скрытый товар и неверный id дают общую 404
    через TradePointNotFound либо ProductNotFound. Отсутствие в продаже допустимо.
    Получить ту же версию контакта и сведения точки, что на витрине. Без commit.
    """
    if product_id is None:
        raise ProductNotFound()
    point = await find_public_trade_point(session, raw_slug)
    row = (
        await session.execute(
            select(Product, ProductCategory.name)
            .join(ProductCategory, ProductCategory.id == Product.category_id)
            .where(Product.id == product_id, storefront_product_condition(point.id))
            # Условие публикации и вся галерея относятся к одной версии товара.
            .options(joinedload(Product.photo_links).joinedload(ProductPhoto.photo, innerjoin=True))
        )
    ).unique().one_or_none()
    if row is None:
        raise ProductNotFound()
    product, category = row
    photos = tuple(photo_view(link.photo, public=True) for link in product.photo_links)
    if not photos:
        raise ProductNotFound()
    return ProductPage(
        point=await load_public_identity(session, point, now),
        product=product_tile(product, photos[0]),
        photos=photos,
        category_name=category,
        description=product.description,
        brand=product.brand,
        origin=product.origin,
        condition=product.condition,
        has_marking_code=product.has_marking_code,
    )
