import uuid
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.catalog.domain.product import ProductInput, add_product, parse_product_input
from app.modules.catalog.domain.product_category import (
    CategoryOption,
    ensure_category_exists,
    list_category_options,
)
from app.modules.catalog.domain.trade_point import (
    can_add_products,
    ensure_can_add_products,
    find_seller_trade_point,
)

# Добавить товар: только к одобренной точке. Новый товар сразу «на проверке»


@dataclass(frozen=True)
class AddProductForm:
    trade_point_id: uuid.UUID
    trade_point_name: str
    # Точка ещё не одобрена — вместо формы объяснение
    can_add_products: bool
    categories: tuple[CategoryOption, ...]


async def load_add_product_form(
    session: AsyncSession, seller_id: uuid.UUID, trade_point_id: uuid.UUID | None
) -> AddProductForm:
    trade_point = await find_seller_trade_point(session, seller_id, trade_point_id)
    return AddProductForm(
        trade_point_id=trade_point.id,
        trade_point_name=trade_point.name,
        can_add_products=can_add_products(trade_point),
        categories=await list_category_options(session),
    )


# Возвращает id нового товара
async def add_point_product(
    session: AsyncSession,
    seller_id: uuid.UUID,
    trade_point_id: uuid.UUID | None,
    raw: ProductInput,
    now: datetime,
) -> uuid.UUID:
    trade_point = await find_seller_trade_point(session, seller_id, trade_point_id)
    ensure_can_add_products(trade_point)
    fields = parse_product_input(raw)
    await ensure_category_exists(session, fields.category_id)
    product = add_product(session, trade_point.id, fields, now)
    await session.commit()
    return product.id
