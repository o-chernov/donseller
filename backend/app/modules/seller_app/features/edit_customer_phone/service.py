"""Отдельный добровольный контакт для покупателей, без подстановки из аккаунта."""

import uuid
from dataclasses import dataclass, field
from datetime import datetime

from sqlalchemy.ext.asyncio import AsyncSession
from uuid6 import uuid7

from app.modules.catalog.domain.errors import ModerationItemChanged
from app.modules.catalog.domain.moderation import ModerationStatus
from app.modules.catalog.domain.trade_point import find_seller_trade_point
from app.modules.catalog.domain.trade_point_phone import (
    TradePointPhone,
    normalize_customer_phone,
)


@dataclass(frozen=True)
class CustomerPhoneForm:
    trade_point_id: uuid.UUID
    phone: str = field(repr=False)
    status: ModerationStatus | None
    rejection_reason: str | None
    revision: uuid.UUID | None


async def load_customer_phone_form(
    session: AsyncSession, seller_id: uuid.UUID, trade_point_id: uuid.UUID | None
) -> CustomerPhoneForm:
    """Только чтение своей точки через find_seller_trade_point либо TradePointNotFound."""
    point = await find_seller_trade_point(session, seller_id, trade_point_id)
    contact = await session.get(TradePointPhone, point.id)
    return CustomerPhoneForm(
        point.id,
        contact.phone if contact else "",
        contact.status if contact else None,
        contact.rejection_reason if contact else None,
        contact.revision if contact else None,
    )


async def save_customer_phone(
    session: AsyncSession,
    seller_id: uuid.UUID,
    trade_point_id: uuid.UUID | None,
    raw_phone: str,
    now: datetime,
) -> None:
    """Проверить владельца, заблокировать точку перед контактом и нормализовать номер.

    Неверный ввод даёт CustomerPhoneInvalid. При смене обновить revision, сбросить
    старое решение и отправить новый номер на подтверждение.
    Повтор того же подтверждённого номера сохраняет решение. Один commit без
    сброса месячных итогов и повторной модерации точки.
    """
    point = await find_seller_trade_point(session, seller_id, trade_point_id, for_update=True)
    number = normalize_customer_phone(raw_phone)
    contact = await session.get(TradePointPhone, point.id, with_for_update=True)
    if contact is None:
        session.add(TradePointPhone(trade_point_id=point.id, phone=number, requested_at=now))
    elif contact.phone != number or contact.status == ModerationStatus.REJECTED:
        contact.phone = number
        contact.revision = uuid7()
        contact.requested_at = now
        contact.status = ModerationStatus.PENDING
        contact.reviewed_by = contact.reviewed_at = contact.rejection_reason = None
    await session.commit()


async def remove_customer_phone(
    session: AsyncSession,
    seller_id: uuid.UUID,
    trade_point_id: uuid.UUID | None,
    revision: uuid.UUID,
) -> None:
    """Удалить только тот контакт, который продавец видел в окне подтверждения."""
    point = await find_seller_trade_point(session, seller_id, trade_point_id, for_update=True)
    contact = await session.get(TradePointPhone, point.id, with_for_update=True)
    if contact is None or contact.revision != revision:
        raise ModerationItemChanged()
    await session.delete(contact)
    await session.commit()
