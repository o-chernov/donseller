import uuid
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.catalog.domain.errors import TradePointNotFound
from app.modules.catalog.domain.moderation import ModeratedItemKind, ModerationStatus
from app.modules.catalog.domain.moderation_decision import RejectionNotice, find_rejection_notice
from app.modules.catalog.domain.photo_set import (
    PhotoLimits,
    find_avatar_to_place,
    find_photos_to_place,
)
from app.modules.catalog.domain.product import count_point_products
from app.modules.catalog.domain.product_category import CategoryOption, list_category_options
from app.modules.catalog.domain.trade_point import (
    TradePointInput,
    apply_trade_point_fields,
    delete_trade_point,
    ensure_slug_free,
    find_seller_trade_point,
    find_trade_point_categories,
    find_trade_point_city,
    parse_trade_point_input,
    trade_point_input_from,
)
from app.modules.cities.domain.city import CityOption, list_city_options
from app.modules.seller_app.domain.photo_limits import find_photo_limits

# Изменить точку: та же форма, что при создании. Правка текста, ссылки,
# направлений, статуса или ИНН, новое фото и новая аватарка отправляют точку
# на проверку снова. Отклонённая точка — с причиной отказа над формой.
# Внизу страницы — удаление точки вместе с товарами


@dataclass(frozen=True)
class TradePointEditForm:
    trade_point_id: uuid.UUID
    trade_point_name: str
    moderation_status: ModerationStatus
    # Причина отказа, если точка отклонена и решение есть в журнале
    rejection: RejectionNotice | None
    values: TradePointInput
    # Сколько товаров удалится вместе с точкой — для окна подтверждения
    products_count: int
    cities: tuple[CityOption, ...]
    categories: tuple[CategoryOption, ...]
    photo_limits: PhotoLimits


async def load_edit_form(
    session: AsyncSession, seller_id: uuid.UUID, trade_point_id: uuid.UUID | None
) -> TradePointEditForm:
    trade_point = await find_seller_trade_point(
        session, seller_id, trade_point_id, with_details=True
    )
    rejection = None
    if trade_point.moderation_status == ModerationStatus.REJECTED:
        rejection = await find_rejection_notice(
            session,
            ModeratedItemKind.TRADE_POINT,
            trade_point.id,
            trade_point.moderation_requested_at,
        )
    return TradePointEditForm(
        trade_point_id=trade_point.id,
        trade_point_name=trade_point.name,
        moderation_status=trade_point.moderation_status,
        rejection=rejection,
        values=trade_point_input_from(trade_point),
        products_count=await count_point_products(session, trade_point.id),
        cities=await list_city_options(session),
        categories=await list_category_options(session),
        photo_limits=(await find_photo_limits(session, seller_id)).trade_point,
    )


# Возвращает, ушла ли точка на проверку снова
async def update_trade_point(
    session: AsyncSession,
    seller_id: uuid.UUID,
    trade_point_id: uuid.UUID | None,
    raw: TradePointInput,
    now: datetime,
) -> bool:
    trade_point = await find_seller_trade_point(
        session, seller_id, trade_point_id, for_update=True, with_details=True
    )
    # id — заранее: после отката точки сохранения атрибуты точки устаревают,
    # и чтение пошло бы в базу
    own_id = trade_point.id
    photo_limits = await find_photo_limits(session, seller_id)
    fields = parse_trade_point_input(raw, photo_limits.trade_point)
    city = await find_trade_point_city(session, fields.city_id)
    categories = await find_trade_point_categories(session, fields.category_ids)
    photos = await find_photos_to_place(session, seller_id, fields.photo_ids)
    avatar = await find_avatar_to_place(session, seller_id, fields.avatar_photo_id)
    await ensure_slug_free(session, fields.slug, except_trade_point_id=own_id)
    try:
        # Правка — в точке сохранения (SAVEPOINT): если ссылку заняла другая
        # точка между проверкой и записью, UNIQUE в базе откатит только правку,
        # а блокировка точки и продавец для страницы останутся. Тогда та же
        # проверка покажет ошибку под полем «Ссылка»; если ссылка свободна,
        # причина другая — ошибка идёт дальше
        async with session.begin_nested():
            sent_to_moderation = apply_trade_point_fields(
                trade_point, fields, city, categories, photos, avatar, now
            )
    except IntegrityError:
        await ensure_slug_free(session, fields.slug, except_trade_point_id=own_id)
        raise
    await session.commit()
    return sent_to_moderation


# Удалить точку насовсем, вместе с товарами. Повторное удаление (двойной клик)
# ничего не делает. Возвращает, была ли точка удалена этим вызовом
async def delete_seller_trade_point(
    session: AsyncSession, seller_id: uuid.UUID, trade_point_id: uuid.UUID | None
) -> bool:
    try:
        trade_point = await find_seller_trade_point(
            session, seller_id, trade_point_id, for_update=True
        )
    except TradePointNotFound:
        return False
    await delete_trade_point(session, trade_point)
    await session.commit()
    return True
