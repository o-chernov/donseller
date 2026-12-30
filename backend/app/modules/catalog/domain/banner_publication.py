"""Цели и причины скрытия афиши. Состояние для чтения не зависит от модели хранения."""

import uuid
from dataclasses import dataclass
from enum import StrEnum

from sqlalchemy import ColumnElement, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.catalog.domain.errors import BannerTargetInvalid
from app.modules.catalog.domain.product import Product
from app.modules.catalog.domain.storefront import visible_product_condition


@dataclass(frozen=True)
class ProductTarget:
    product_id: uuid.UUID


@dataclass(frozen=True)
class CategoryTarget:
    category_id: uuid.UUID


type BannerTarget = ProductTarget | CategoryTarget


class BannerHiddenReason(StrEnum):
    """Пояснение владельцу на текущий момент. В таблицу не записывается."""

    POINT_UNAVAILABLE = "point_unavailable"
    DISABLED = "disabled"
    NOT_APPROVED = "not_approved"
    PUBLISHING = "publishing"
    WITHDRAWN = "withdrawn"
    NOT_STARTED = "not_started"
    EXPIRED = "expired"
    MISSING_TARGET = "missing_target"
    TARGET_UNAVAILABLE = "target_unavailable"


def target_product_condition(target: BannerTarget) -> ColumnElement[bool]:
    """Какие товары соответствуют цели. Точку и условия доступности проверяет вызывающий запрос."""
    if isinstance(target, ProductTarget):
        return Product.id == target.product_id
    return Product.category_id == target.category_id


async def require_banner_target(
    session: AsyncSession, trade_point_id: uuid.UUID, target: BannerTarget
) -> None:
    """Проверить при сохранении, что товар свой или в точке есть такая категория.

    Иначе BannerTargetInvalid. При показе дополнительно требуется доступный
    товар в наличии. Проверка не завершает транзакцию вызывающего сервиса.
    """
    product = await session.scalar(
        select(Product.id)
        .where(
            Product.trade_point_id == trade_point_id,
            target_product_condition(target),
            visible_product_condition(),
        )
        .order_by(Product.id)
        .limit(1)
        .with_for_update(read=True)
    )
    if product is None:
        raise BannerTargetInvalid()
