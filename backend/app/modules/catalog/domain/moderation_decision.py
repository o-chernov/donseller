import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import ForeignKey, Index, String, func, select
from sqlalchemy.dialects.postgresql import JSONB, distinct_on
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column
from uuid6 import uuid7

from app.core.database import Base
from app.core.outbox import add_event
from app.modules.catalog.domain.events import CatalogEvent
from app.modules.catalog.domain.moderation import (
    REJECTION_COMMENT_MAX_LENGTH,
    STATUS_BY_VERDICT,
    ModeratedItemKind,
    ModerationSubject,
    ModerationVerdict,
    Moderator,
    ModeratorKind,
    Rejection,
    RejectionReason,
    should_apply_verdict,
)
from app.modules.catalog.domain.photo_publication import schedule_approved_photos

# Журнал решений проверки: только дополняется, каждое решение — новая строка,
# действует последнее. Решение записывает одно правило для админа и ИИ
# (record_approval, record_rejection): статус записи меняется в той же
# транзакции, что и журнал, поэтому они не расходятся


class ModerationDecision(Base):
    __tablename__ = "moderation_decisions"
    # Последнее решение о записи ищется по item_id и времени
    __table_args__ = (
        Index("ix_moderation_decisions_item_id_created_at", "item_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid7)
    item_kind: Mapped[ModeratedItemKind]
    # Без внешнего ключа: запись журнала переживает удаление точки или товара.
    # Видно, например, что продавец выставлял запрещённое и удалял после отказа
    item_id: Mapped[uuid.UUID]
    seller_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    # Версия записи, о которой решение: время её отправки на проверку
    moderation_requested_at: Mapped[datetime]
    # Копия проверенного текста: при обжаловании видно, что было в тексте,
    # даже если продавец потом его изменил или удалил запись
    checked_content: Mapped[dict[str, Any]] = mapped_column(JSONB)
    verdict: Mapped[ModerationVerdict]
    # Причина и комментарий есть только у отказа
    reason: Mapped[RejectionReason | None]
    comment: Mapped[str | None] = mapped_column(String(REJECTION_COMMENT_MAX_LENGTH))
    moderator_kind: Mapped[ModeratorKind]
    # Админ, принявший решение. Если аккаунт админа удалят, запись останется
    admin_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


# Событие — только у решений, на которые реагирует подписчик (письмо продавцу)
_DECISION_EVENTS = {
    (ModeratedItemKind.TRADE_POINT, ModerationVerdict.APPROVED): CatalogEvent.TRADE_POINT_APPROVED,
    (ModeratedItemKind.TRADE_POINT, ModerationVerdict.REJECTED): CatalogEvent.TRADE_POINT_REJECTED,
    (ModeratedItemKind.PRODUCT, ModerationVerdict.REJECTED): CatalogEvent.PRODUCT_REJECTED,
}


def _record_verdict(
    session: AsyncSession,
    subject: ModerationSubject,
    verdict: ModerationVerdict,
    rejection: Rejection | None,
    moderator: Moderator,
) -> None:
    decision = ModerationDecision(
        id=uuid7(),
        item_kind=subject.kind,
        item_id=subject.item_id,
        seller_id=subject.seller_id,
        moderation_requested_at=subject.item.moderation_requested_at,
        checked_content=dict(subject.content),
        verdict=verdict,
        reason=rejection.reason if rejection is not None else None,
        comment=rejection.comment if rejection is not None else None,
        moderator_kind=moderator.kind,
        admin_id=moderator.admin_id,
    )
    session.add(decision)
    subject.item.moderation_status = STATUS_BY_VERDICT[verdict]
    event = _DECISION_EVENTS.get((subject.kind, verdict))
    if event is not None:
        add_event(session, event, {"decision_id": str(decision.id)})


# Одобрить запись — правило для админа и ИИ. checked_requested_at — версия,
# которую видел проверяющий (время отправки на проверку). Статус, журнал
# и событие для письма — в одной транзакции, коммитит вызвавший сервис.
# Возвращает, применено ли решение: повтор того же ничего не меняет
async def record_approval(
    session: AsyncSession,
    subject: ModerationSubject,
    checked_requested_at: datetime,
    moderator: Moderator,
) -> bool:
    if not should_apply_verdict(subject.item, ModerationVerdict.APPROVED, checked_requested_at):
        return False
    await schedule_approved_photos(session, subject)
    _record_verdict(session, subject, ModerationVerdict.APPROVED, None, moderator)
    return True


# Отклонить запись: то же правило, причина и комментарий — из parse_rejection
def record_rejection(
    session: AsyncSession,
    subject: ModerationSubject,
    rejection: Rejection,
    checked_requested_at: datetime,
    moderator: Moderator,
) -> bool:
    if not should_apply_verdict(subject.item, ModerationVerdict.REJECTED, checked_requested_at):
        return False
    _record_verdict(session, subject, ModerationVerdict.REJECTED, rejection, moderator)
    return True


# Последнее решение о каждой из записей: {item_id: решение}. Один запрос
# DISTINCT ON для всего списка
async def find_latest_decisions(
    session: AsyncSession, kind: ModeratedItemKind, item_ids: Sequence[uuid.UUID]
) -> dict[uuid.UUID, ModerationDecision]:
    if not item_ids:
        return {}
    decisions = await session.scalars(
        select(ModerationDecision)
        .ext(distinct_on(ModerationDecision.item_id))
        .where(ModerationDecision.item_kind == kind, ModerationDecision.item_id.in_(item_ids))
        .order_by(
            ModerationDecision.item_id,
            ModerationDecision.created_at.desc(),
            ModerationDecision.id.desc(),
        )
    )
    return {decision.item_id: decision for decision in decisions}


# Отказ, который продавец видит у записи: причина, комментарий и дата
@dataclass(frozen=True)
class RejectionNotice:
    reason: RejectionReason
    comment: str | None
    decided_at: datetime


# Действующий отказ: последнее решение о записи, если это отказ о её текущей
# версии. Статус поставили запросом в базе (журнала нет) или продавец уже
# отправил запись снова — отказа нет, страница покажет общий текст
def current_rejection(
    decision: ModerationDecision | None, requested_at: datetime
) -> RejectionNotice | None:
    if decision is None or decision.verdict != ModerationVerdict.REJECTED:
        return None
    if decision.reason is None or decision.moderation_requested_at != requested_at:
        return None
    return RejectionNotice(
        reason=decision.reason, comment=decision.comment, decided_at=decision.created_at
    )


# Действующие отказы для записей: на входе id и текущее время отправки
# каждой, на выходе {id: отказ} — только у тех, где отказ есть
async def find_rejection_notices(
    session: AsyncSession,
    kind: ModeratedItemKind,
    items: Sequence[tuple[uuid.UUID, datetime]],
) -> dict[uuid.UUID, RejectionNotice]:
    decisions = await find_latest_decisions(session, kind, [item_id for item_id, _ in items])
    notices: dict[uuid.UUID, RejectionNotice] = {}
    for item_id, requested_at in items:
        notice = current_rejection(decisions.get(item_id), requested_at)
        if notice is not None:
            notices[item_id] = notice
    return notices


async def find_rejection_notice(
    session: AsyncSession, kind: ModeratedItemKind, item_id: uuid.UUID, requested_at: datetime
) -> RejectionNotice | None:
    notices = await find_rejection_notices(session, kind, [(item_id, requested_at)])
    return notices.get(item_id)
