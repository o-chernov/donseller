import uuid
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.catalog.domain.moderation import ModeratedItemKind, ModerationStatus
from app.modules.catalog.domain.moderation_decision import RejectionNotice, find_rejection_notice
from app.modules.catalog.domain.product import (
    ProductInput,
    apply_product_fields,
    find_point_product,
    parse_product_input,
    product_input_from,
)
from app.modules.catalog.domain.product_category import (
    CategoryOption,
    ensure_category_exists,
    list_category_options,
)
from app.modules.catalog.domain.trade_point import find_seller_trade_point

# Изменить товар. Правка текста (название, бренд, страна-изготовитель,
# описание) отправляет товар на проверку снова; цена, единица, наличие,
# категория, состояние и отметка маркировки — без проверки.
# Отклонённый товар — с причиной отказа над формой


@dataclass(frozen=True)
class EditProductForm:
    trade_point_id: uuid.UUID
    trade_point_name: str
    product_id: uuid.UUID
    product_name: str
    moderation_status: ModerationStatus
    # Причина отказа, если товар отклонён и решение есть в журнале
    rejection: RejectionNotice | None
    values: ProductInput
    categories: tuple[CategoryOption, ...]


async def load_edit_product_form(
    session: AsyncSession,
    seller_id: uuid.UUID,
    trade_point_id: uuid.UUID | None,
    product_id: uuid.UUID | None,
) -> EditProductForm:
    trade_point = await find_seller_trade_point(session, seller_id, trade_point_id)
    product = await find_point_product(session, trade_point.id, product_id)
    rejection = None
    if product.moderation_status == ModerationStatus.REJECTED:
        rejection = await find_rejection_notice(
            session, ModeratedItemKind.PRODUCT, product.id, product.moderation_requested_at
        )
    return EditProductForm(
        trade_point_id=trade_point.id,
        trade_point_name=trade_point.name,
        product_id=product.id,
        product_name=product.name,
        moderation_status=product.moderation_status,
        rejection=rejection,
        values=product_input_from(product),
        categories=await list_category_options(session),
    )


# Возвращает, ушёл ли товар на проверку снова
async def update_point_product(
    session: AsyncSession,
    seller_id: uuid.UUID,
    trade_point_id: uuid.UUID | None,
    product_id: uuid.UUID | None,
    raw: ProductInput,
    now: datetime,
) -> bool:
    trade_point = await find_seller_trade_point(session, seller_id, trade_point_id)
    product = await find_point_product(session, trade_point.id, product_id, for_update=True)
    fields = parse_product_input(raw)
    await ensure_category_exists(session, fields.category_id)
    sent_to_moderation = apply_product_fields(product, fields, now)
    await session.commit()
    return sent_to_moderation
