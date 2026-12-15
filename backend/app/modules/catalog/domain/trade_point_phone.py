"""Контакт для покупателей. Версия меняется вместе с нормализованным номером."""

import re
import uuid
from datetime import datetime

from sqlalchemy import ColumnElement, ForeignKey, and_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column
from uuid6 import uuid7

from app.core.database import Base
from app.core.text_input import clean_multiline
from app.modules.catalog.domain.errors import (
    CustomerPhoneInvalid,
    ModerationItemChanged,
    PhoneRejectionReasonRequired,
    RejectionCommentTooLong,
)
from app.modules.catalog.domain.moderation import (
    REJECTION_COMMENT_MAX_LENGTH,
    STATUS_BY_VERDICT,
    ModerationStatus,
    ModerationVerdict,
)
from app.modules.catalog.domain.storefront import public_trade_point_condition
from app.modules.catalog.domain.trade_point import TradePoint


class TradePointPhone(Base):
    """Только текущий номер. При удалении контакта счётчики точки сохраняются."""

    __tablename__ = "trade_point_phones"

    trade_point_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("trade_points.id", ondelete="CASCADE"), primary_key=True
    )
    phone: Mapped[str]
    # Отдельная версия защищает от старой формы даже при возврате к тому же номеру.
    revision: Mapped[uuid.UUID] = mapped_column(default=uuid7)
    status: Mapped[ModerationStatus] = mapped_column(default=ModerationStatus.PENDING)
    requested_at: Mapped[datetime]
    reviewed_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    reviewed_at: Mapped[datetime | None]
    rejection_reason: Mapped[str | None]


def normalize_customer_phone(raw_phone: str) -> str:
    """Вернуть единое представление или CustomerPhoneInvalid. Удаление выполняется отдельно.

    Номер аккаунта не использовать. Значение не включать в исключения и логи.
    """
    raw = raw_phone.strip()
    number = re.sub(r"[ ()-]", "", raw)
    if re.fullmatch(r"[78][0-9]{10}", number):
        number = "+7" + number[1:]
    if not re.fullmatch(r"\+[1-9][0-9]{7,14}", number):
        raise CustomerPhoneInvalid()
    return number


def confirmed_phone_condition(trade_point_id: uuid.UUID) -> ColumnElement[bool]:
    """Один допуск для выдачи кнопки и повторной проверки при показе номера."""
    return and_(
        TradePointPhone.trade_point_id == trade_point_id,
        TradePointPhone.status == ModerationStatus.APPROVED,
        select(TradePoint.id)
        .where(TradePoint.id == TradePointPhone.trade_point_id, public_trade_point_condition())
        .correlate(TradePointPhone)
        .exists(),
    )


async def confirmed_phone_revision(session: AsyncSession, trade_point_id: uuid.UUID) -> uuid.UUID | None:
    """Выбрать только версию подтверждённого контакта доступной точки для кнопки.

    Отсутствие контакта или права показа даёт None. Не загружать номер при GET.
    """
    return await session.scalar(
        select(TradePointPhone.revision).where(confirmed_phone_condition(trade_point_id))
    )


def apply_phone_verdict(
    contact: TradePointPhone,
    checked_revision: uuid.UUID,
    verdict: ModerationVerdict,
    admin_id: uuid.UUID,
    reason: str,
    now: datetime,
) -> None:
    """Принять решение только о проверенной версии под блокировкой сервиса.

    Отказ без причины даёт PhoneRejectionReasonRequired. Повтор идемпотентен,
    старая версия или конфликт дают ModerationItemChanged. Без commit и писем о точке.
    """
    if contact.revision != checked_revision:
        raise ModerationItemChanged()
    status = STATUS_BY_VERDICT[verdict]
    if contact.status == status:
        return
    if contact.status != ModerationStatus.PENDING:
        raise ModerationItemChanged()
    comment = clean_multiline(reason) if verdict == ModerationVerdict.REJECTED else None
    if verdict == ModerationVerdict.REJECTED and not comment:
        raise PhoneRejectionReasonRequired()
    if comment and len(comment) > REJECTION_COMMENT_MAX_LENGTH:
        raise RejectionCommentTooLong(max_length=REJECTION_COMMENT_MAX_LENGTH)
    contact.status = status
    contact.reviewed_by = admin_id
    contact.reviewed_at = now
    contact.rejection_reason = comment
