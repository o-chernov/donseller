import uuid
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.catalog.domain.photo_set import PhotoLimits, find_photos_to_place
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
    is_waiting_for_city,
)
from app.modules.product_by_photo.domain.access import AssistanceForm, load_assistance_form
from app.modules.product_by_photo.domain.settings import AvailableModels
from app.modules.seller_app.domain.photo_limits import find_photo_limits, photo_limits_for
from app.modules.tariffs.domain.tariff import find_seller_tariff

# Добавить товар: только к одобренной точке в подключённом городе (правило
# catalog, ему нужен город точки — поэтому точка с деталями). Новый товар
# сразу «на проверке»


@dataclass(frozen=True)
class AddProductForm:
    """Данные формы. Необязательный блок помощника доступен только при создании.

    Один тариф определяет независимые условия галереи и помощника.
    Отсутствие блока не влияет на ручное заполнение и отправку на проверку.
    """

    trade_point_id: uuid.UUID
    trade_point_name: str
    # Точка не одобрена или ждёт город — вместо формы объяснение
    can_add_products: bool
    is_waiting_for_city: bool
    categories: tuple[CategoryOption, ...]
    photo_limits: PhotoLimits
    assistance: AssistanceForm | None = None


async def load_add_product_form(
    session: AsyncSession, seller_id: uuid.UUID, trade_point_id: uuid.UUID | None,
    *, assistance_available: bool, available: AvailableModels, now: datetime,
) -> AddProductForm:
    trade_point = await find_seller_trade_point(
        session, seller_id, trade_point_id, with_details=True
    )
    allowed = can_add_products(trade_point)
    tariff = await find_seller_tariff(session, seller_id)
    assistance = None
    if allowed and assistance_available:
        assistance = await load_assistance_form(session, seller_id, tariff, now, available=available)
    return AddProductForm(
        trade_point_id=trade_point.id,
        trade_point_name=trade_point.name,
        can_add_products=allowed,
        is_waiting_for_city=is_waiting_for_city(trade_point),
        categories=await list_category_options(session),
        photo_limits=photo_limits_for(tariff).product,
        assistance=assistance,
    )


# Возвращает id нового товара
async def add_point_product(
    session: AsyncSession,
    seller_id: uuid.UUID,
    trade_point_id: uuid.UUID | None,
    raw: ProductInput,
    now: datetime,
) -> uuid.UUID:
    trade_point = await find_seller_trade_point(
        session, seller_id, trade_point_id, with_details=True
    )
    ensure_can_add_products(trade_point)
    photo_limits = await find_photo_limits(session, seller_id)
    fields = parse_product_input(raw, photo_limits.product)
    await ensure_category_exists(session, fields.category_id)
    photos = await find_photos_to_place(session, seller_id, fields.photo_ids)
    product = add_product(session, trade_point.id, fields, photos, now)
    await session.commit()
    return product.id
