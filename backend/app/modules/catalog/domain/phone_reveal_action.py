"""Краткоживущая защита от повторной отправки. В таблице только погашенные ключи."""

import uuid
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


class UsedPhoneRevealAction(Base):
    __tablename__ = "used_phone_reveal_actions"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    expires_at: Mapped[datetime] = mapped_column(index=True)


@dataclass(frozen=True)
class PhoneRevealAction:
    """Проверенные данные одного нажатия. Для самой витрины product_id отсутствует."""

    id: uuid.UUID
    trade_point_id: uuid.UUID
    phone_revision: uuid.UUID
    product_id: uuid.UUID | None
    expires_at: datetime


async def claim_reveal_action(session: AsyncSession, action: PhoneRevealAction, now: datetime) -> bool:
    """Занять действующий ключ один раз, включая одновременную отправку.

    Просроченный ключ недействителен даже после уборки. Повтор возвращает False.
    Не коммитить до записи счётчика тем же сервисом.
    """
    if action.expires_at <= now:
        return False
    claimed = await session.scalar(
        insert(UsedPhoneRevealAction)
        .values(id=action.id, expires_at=action.expires_at)
        .on_conflict_do_nothing()
        .returning(UsedPhoneRevealAction.id)
    )
    return claimed is not None
