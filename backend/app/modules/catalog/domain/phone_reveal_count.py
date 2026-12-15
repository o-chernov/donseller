"""Агрегаты раскрытий телефона. Сведений о посетителях и самом номере здесь нет."""

import uuid
from datetime import datetime
from enum import StrEnum

from sqlalchemy import ForeignKey, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base
from app.core.local_time import DISPLAY_TIMEZONE, local_day_start_utc


class PhoneRevealSource(StrEnum):
    STOREFRONT = "storefront"
    PRODUCT = "product"


class PhoneRevealCount(Base):
    """Один итог на точку, местный месяц и источник. Уникальность задаёт составной PK."""

    __tablename__ = "phone_reveal_counts"

    trade_point_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("trade_points.id", ondelete="CASCADE"), primary_key=True
    )
    month: Mapped[datetime] = mapped_column(primary_key=True)
    source: Mapped[PhoneRevealSource] = mapped_column(primary_key=True)
    count: Mapped[int]


def reveal_month(now: datetime) -> datetime:
    """Начало местного месяца в UTC через local_day_start_utc для чтения и записи."""
    return local_day_start_utc(now.astimezone(DISPLAY_TIMEZONE).date().replace(day=1))


async def increment_reveal_count(
    session: AsyncSession,
    trade_point_id: uuid.UUID,
    source: PhoneRevealSource,
    now: datetime,
) -> None:
    """Атомарно прибавить единицу за reveal_month(now) в транзакции погашения.

    Первое нажатие создаёт строку. Параллельные прибавки не теряются.
    """
    statement = insert(PhoneRevealCount).values(
        trade_point_id=trade_point_id, month=reveal_month(now), source=source, count=1
    )
    await session.execute(
        statement.on_conflict_do_update(
            index_elements=["trade_point_id", "month", "source"],
            set_={"count": PhoneRevealCount.count + 1},
        )
    )


async def find_reveal_counts(
    session: AsyncSession, trade_point_id: uuid.UUID, month: datetime
) -> dict[PhoneRevealSource, int]:
    """Прочитать только указанный период одной проверенной владельцем точки.

    Передать стратегии имеющиеся строки. Отсутствующий источник означает ноль.
    """
    rows = await session.execute(
        select(PhoneRevealCount.source, PhoneRevealCount.count).where(
            PhoneRevealCount.trade_point_id == trade_point_id, PhoneRevealCount.month == month
        )
    )
    return {source: count for source, count in rows}
