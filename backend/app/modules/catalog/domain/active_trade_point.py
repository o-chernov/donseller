import uuid
from dataclasses import dataclass

from sqlalchemy import ColumnElement, Select, and_, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.catalog.domain.allowed_trade_point import allowed_trade_point_condition
from app.modules.catalog.domain.moderation import ModerationStatus
from app.modules.catalog.domain.product import Product
from app.modules.catalog.domain.product_category import ProductCategory
from app.modules.catalog.domain.product_photo import ProductPhoto
from app.modules.catalog.domain.trade_point import TradePoint, trade_point_categories

# Активная точка: одобрена, допущена (продавец не заблокирован, город
# подключён) и набрала порог товаров хотя бы в одном из своих направлений.
# Порог у каждого направления свой (ProductCategory.activity_threshold).
# Одно правило для мест в акциях, админки и кабинета продавца, потом —
# для каталога. Наличие на порог не влияет: оно меняется каждый день,
# а статус точки мигать не должен


# Какие товары считаются: одобрены, не скрыты продавцом и с фото. Товар
# на повторной проверке после правки не считается: для мест это неважно
# (место навсегда), а каталогу понадобится — пометка в future-notes.md
def counted_product_condition() -> ColumnElement[bool]:
    return and_(
        Product.moderation_status == ModerationStatus.APPROVED,
        Product.is_hidden.is_(False),
        select(ProductPhoto.photo_id)
        .where(ProductPhoto.product_id == Product.id)
        .correlate(Product)
        .exists(),
    )


# Пары (точка, направление), в которых порог набран. Одобрение и допуск
# точки — внутри: вызывающий добавляет только свои условия (город) и колонки.
# Колонки, зависящие от первичных ключей точки и категории (город точки,
# позиция категории), PostgreSQL разрешает и при GROUP BY по этим ключам
def active_directions() -> Select[tuple[uuid.UUID, uuid.UUID]]:
    return (
        select(
            TradePoint.id.label("trade_point_id"),
            ProductCategory.id.label("category_id"),
        )
        .join(trade_point_categories, trade_point_categories.c.trade_point_id == TradePoint.id)
        .join(ProductCategory, ProductCategory.id == trade_point_categories.c.category_id)
        .join(
            Product,
            and_(Product.trade_point_id == TradePoint.id, Product.category_id == ProductCategory.id),
        )
        .where(
            TradePoint.moderation_status == ModerationStatus.APPROVED,
            allowed_trade_point_condition(),
            counted_product_condition(),
        )
        .group_by(TradePoint.id, ProductCategory.id)
        .having(func.count(Product.id) >= ProductCategory.activity_threshold)
    )


# Направления, в которых точка набрала порог; пусто — точка не активна
async def find_active_category_ids(
    session: AsyncSession, trade_point_id: uuid.UUID
) -> frozenset[uuid.UUID]:
    rows = await session.execute(active_directions().where(TradePoint.id == trade_point_id))
    return frozenset(category_id for _, category_id in rows)


# Сколько товаров набрано в направлении — для кабинета продавца
@dataclass(frozen=True)
class DirectionProgress:
    category_id: uuid.UUID
    category_name: str
    products_count: int
    activity_threshold: int

    @property
    def is_reached(self) -> bool:
        return self.products_count >= self.activity_threshold

    # Сколько товаров не хватает до порога
    @property
    def missing(self) -> int:
        return max(self.activity_threshold - self.products_count, 0)


# Счёт по каждому направлению точки, в порядке списка. Направления точки
# должны быть загружены (with_details=True)
async def find_direction_progress(
    session: AsyncSession, trade_point: TradePoint
) -> tuple[DirectionProgress, ...]:
    category_ids = [category.id for category in trade_point.categories]
    counts: dict[uuid.UUID, int] = {}
    if category_ids:
        rows = await session.execute(
            select(Product.category_id, func.count())
            .where(
                Product.trade_point_id == trade_point.id,
                Product.category_id.in_(category_ids),
                counted_product_condition(),
            )
            .group_by(Product.category_id)
        )
        counts = {category_id: count for category_id, count in rows}
    return tuple(
        DirectionProgress(
            category_id=category.id,
            category_name=category.name,
            products_count=counts.get(category.id, 0),
            activity_threshold=category.activity_threshold,
        )
        for category in trade_point.categories
    )
