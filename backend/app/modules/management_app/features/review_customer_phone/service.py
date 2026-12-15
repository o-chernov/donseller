"""Личная проверка номера администратором, отдельно от очереди контента."""

import uuid
from dataclasses import dataclass, field
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.catalog.domain.errors import ModerationItemChanged
from app.modules.catalog.domain.moderation import ModerationStatus, ModerationVerdict
from app.modules.catalog.domain.trade_point import TradePoint
from app.modules.catalog.domain.trade_point_phone import (
    TradePointPhone,
    apply_phone_verdict,
)


@dataclass(frozen=True)
class PhoneToReview:
    trade_point_id: uuid.UUID
    trade_point_name: str
    phone: str = field(repr=False)
    revision: uuid.UUID
    requested_at: datetime


@dataclass(frozen=True)
class PhoneQueue:
    items: tuple[PhoneToReview, ...]
    has_more: bool


async def load_phone_queue(session: AsyncSession, shown: int) -> PhoneQueue:
    """Только для AdminDep. Получить порцию ожидающих номеров, старые первыми.

    Для каждого решения вернуть точную revision. Только чтение без журнала номеров.
    """
    rows = (
        await session.execute(
            select(TradePointPhone, TradePoint.name)
            .join(TradePoint, TradePoint.id == TradePointPhone.trade_point_id)
            .where(TradePointPhone.status == ModerationStatus.PENDING)
            .order_by(TradePointPhone.requested_at, TradePointPhone.trade_point_id)
            .limit(shown + 1)
        )
    ).all()
    return PhoneQueue(
        tuple(
            PhoneToReview(row.trade_point_id, name, row.phone, row.revision, row.requested_at)
            for row, name in rows[:shown]
        ),
        len(rows) > shown,
    )


async def review_customer_phone(
    session: AsyncSession,
    admin_id: uuid.UUID,
    trade_point_id: uuid.UUID | None,
    checked_revision: uuid.UUID | None,
    verdict: ModerationVerdict,
    reason: str,
    now: datetime,
) -> None:
    """Заблокировать точку, затем контакт. Нет версии или записи — ModerationItemChanged.

    Вызвать apply_phone_verdict и завершить транзакцию. Отказ без причины
    возвращает ошибку поля. Не копировать номер в историю модерации.
    """
    if not trade_point_id or not checked_revision:
        raise ModerationItemChanged()
    point = await session.get(TradePoint, trade_point_id, with_for_update=True)
    if point is None:
        raise ModerationItemChanged()
    contact = await session.get(TradePointPhone, point.id, with_for_update=True)
    if contact is None:
        raise ModerationItemChanged()
    apply_phone_verdict(contact, checked_revision, verdict, admin_id, reason, now)
    await session.commit()
