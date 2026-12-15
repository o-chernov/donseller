"""Одно действие для витрины и товара. Допускаются покупатели без аккаунта."""

import uuid
from dataclasses import dataclass, field
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.catalog.domain.errors import (
    CustomerPhoneUnavailable,
    TradePointNotFound,
)
from app.modules.catalog.domain.phone_reveal_action import (
    PhoneRevealAction,
    claim_reveal_action,
)
from app.modules.catalog.domain.phone_reveal_count import (
    PhoneRevealSource,
    increment_reveal_count,
)
from app.modules.catalog.domain.product import Product
from app.modules.catalog.domain.storefront import (
    public_slug,
    public_trade_point_condition,
    storefront_product_condition,
)
from app.modules.catalog.domain.trade_point import TradePoint
from app.modules.catalog.domain.trade_point_phone import (
    TradePointPhone,
    confirmed_phone_condition,
)


@dataclass(frozen=True)
class RevealedPhone:
    """Единственный покупательский ответ с номером. Не выводить в логи."""

    phone: str = field(repr=False)


async def reveal_phone(
    session: AsyncSession,
    raw_slug: str,
    action: PhoneRevealAction,
    viewer_id: uuid.UUID | None,
    now: datetime,
) -> RevealedPhone:
    """Повторно проверить публичность, привязку действия и одобренную версию.

    Блокировать по порядку точку, товар при наличии product_id и контакт.
    Допуск для номера общий с формой. Любая недоступность, включая
    смену номера, даёт CustomerPhoneUnavailable без раскрытия нового значения.
    Источник следует из проверенного товара. Не принимать его из полей формы.

    Погасить действие и атомарно учесть успешное раскрытие одним commit.
    Повтор не прибавляет нажатий. Владелец своей точки не участвует в подсчёте.
    Вернуть номер только после успешного завершения транзакции.
    """
    try:
        slug = public_slug(raw_slug)
    except TradePointNotFound:
        raise CustomerPhoneUnavailable() from None
    if action.expires_at <= now:
        raise CustomerPhoneUnavailable()
    seller_id = await session.scalar(
        select(TradePoint.seller_id)
        .where(
            TradePoint.id == action.trade_point_id,
            TradePoint.slug == slug,
            public_trade_point_condition(),
        )
        .with_for_update(read=True)
    )
    if seller_id is None:
        raise CustomerPhoneUnavailable()
    source = PhoneRevealSource.STOREFRONT
    if action.product_id is not None:
        product_id = await session.scalar(
            select(Product.id)
            .where(Product.id == action.product_id, storefront_product_condition(action.trade_point_id))
            .with_for_update(read=True)
        )
        if product_id is None:
            raise CustomerPhoneUnavailable()
        source = PhoneRevealSource.PRODUCT
    phone = await session.scalar(
        select(TradePointPhone.phone)
        .where(
            confirmed_phone_condition(action.trade_point_id),
            TradePointPhone.revision == action.phone_revision,
        )
        .with_for_update(read=True)
    )
    if not phone:
        raise CustomerPhoneUnavailable()
    claimed = await claim_reveal_action(session, action, now)
    if claimed and viewer_id != seller_id:
        await increment_reveal_count(session, action.trade_point_id, source, now)
    await session.commit()
    return RevealedPhone(phone)
