import uuid
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.catalog.domain.moderation import ModeratedItemKind, ModerationStatus
from app.modules.catalog.domain.moderation_decision import RejectionNotice, find_rejection_notice
from app.modules.catalog.domain.photo_set import PhotoLimits, find_photos_to_place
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
from app.modules.seller_app.domain.photo_limits import find_photo_limits

# Изменить товар. Правка текста (название, бренд, страна-изготовитель,
# описание) и новое фото отправляют товар на проверку снова; цена, единица,
# наличие, категория, состояние, отметка маркировки, порядок фото и удаление
# лишнего — без проверки. Отклонённый товар — с причиной отказа над формой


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
    photo_limits: PhotoLimits


async def load_edit_product_form(
    session: AsyncSession,
    seller_id: uuid.UUID,
    trade_point_id: uuid.UUID | None,
    product_id: uuid.UUID | None,
) -> EditProductForm:
    trade_point = await find_seller_trade_point(session, seller_id, trade_point_id)
    product = await find_point_product(session, trade_point.id, product_id, with_photos=True)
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
        photo_limits=(await find_photo_limits(session, seller_id)).product,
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
    product = await find_point_product(
        session, trade_point.id, product_id, for_update=True, with_photos=True
    )
    photo_limits = await find_photo_limits(session, seller_id)
    fields = parse_product_input(raw, photo_limits.product)
    await ensure_category_exists(session, fields.category_id)
    photos = await find_photos_to_place(session, seller_id, fields.photo_ids)
    sent_to_moderation = apply_product_fields(product, fields, photos, now)
    await session.commit()
    return sent_to_moderation
