import uuid
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.catalog.domain.city import CityOption, ensure_city_exists, list_city_options
from app.modules.catalog.domain.errors import TradePointNotFound
from app.modules.catalog.domain.moderation import ModeratedItemKind, ModerationStatus
from app.modules.catalog.domain.moderation_decision import RejectionNotice, find_rejection_notice
from app.modules.catalog.domain.product import count_point_products
from app.modules.catalog.domain.trade_point import (
    TradePointInput,
    apply_trade_point_fields,
    delete_trade_point,
    find_seller_trade_point,
    parse_trade_point_input,
    trade_point_input_from,
)

# Изменить точку: та же форма, что при создании. Правка текста отправляет
# точку на проверку снова. Отклонённая точка — с причиной отказа над формой.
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


async def load_edit_form(
    session: AsyncSession, seller_id: uuid.UUID, trade_point_id: uuid.UUID | None
) -> TradePointEditForm:
    trade_point = await find_seller_trade_point(session, seller_id, trade_point_id)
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
        session, seller_id, trade_point_id, for_update=True
    )
    fields = parse_trade_point_input(raw)
    await ensure_city_exists(session, fields.city_id)
    sent_to_moderation = apply_trade_point_fields(trade_point, fields, now)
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
