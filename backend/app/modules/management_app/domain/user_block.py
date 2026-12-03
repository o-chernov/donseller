import uuid
from collections.abc import Sequence
from datetime import datetime
from enum import StrEnum

from sqlalchemy import ForeignKey, Index, String, func, select
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column
from uuid6 import uuid7

from app.core.database import Base
from app.core.errors import AppError, ValidationFailed
from app.core.text_input import clean_multiline
from app.modules.auth.domain.user import User, UserRole
from app.modules.management_app.domain.errors import (
    BlockCommentRequired,
    BlockCommentTooLong,
    BlockReasonRequired,
    UserCannotBeBlocked,
)

# Комментарий администратора к блокировке — не длиннее 500 символов
BLOCK_COMMENT_MAX_LENGTH = 500
# Блокировать можно только продавцов и покупателей. Админа, в том числе себя,
# нельзя: так не получится случайно потерять доступ к управлению
BLOCKABLE_ROLES = frozenset({UserRole.SELLER, UserRole.BUYER})


# Категория причины блокировки. Названия для людей — в шаблоне
# management_app/templates/block_reasons.html. Список меняется выпуском
class BlockReason(StrEnum):
    SPAM = "spam"
    FRAUD = "fraud"
    PROHIBITED_GOODS = "prohibited_goods"
    MISLEADING_INFO = "misleading_info"
    ABUSE = "abuse"
    OTHER = "other"


class UserBlockAction(StrEnum):
    BLOCKED = "blocked"
    UNBLOCKED = "unblocked"


# Журнал решений о блокировке: только дополняется. Каждое решение —
# новая строка, действует последнее. Сам доступ закрывает статус в users
# (правило auth), он меняется в той же транзакции, что и запись в журнал
class UserBlock(Base):
    __tablename__ = "user_blocks"
    # Последнее решение по пользователю ищется по user_id и времени
    __table_args__ = (Index("ix_user_blocks_user_id_created_at", "user_id", "created_at"),)

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid7)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    action: Mapped[UserBlockAction]
    # Причина и комментарий есть только у блокировки
    reason: Mapped[BlockReason | None]
    comment: Mapped[str | None] = mapped_column(String(BLOCK_COMMENT_MAX_LENGTH))
    # Кто принял решение. Если аккаунт админа удалят, запись в журнале останется
    admin_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


# Можно ли блокировать этого пользователя
def can_be_blocked(user: User) -> bool:
    return user.role in BLOCKABLE_ROLES


def ensure_can_be_blocked(user: User) -> None:
    if not can_be_blocked(user):
        raise UserCannotBeBlocked()


# Причина из формы: категория обязательна, комментарий — до 500 символов.
# Для «Другого нарушения» комментарий обязателен: иначе непонятно, за что.
# Комментарий чистится как любой текст из формы (core/text_input.py): символ
# NUL PostgreSQL не принял бы, и вместо блокировки была бы ошибка 500
def parse_block_reason(raw_reason: str, raw_comment: str) -> tuple[BlockReason, str | None]:
    errors: list[AppError] = []
    reason: BlockReason | None = None
    try:
        reason = BlockReason(raw_reason)
    except ValueError:
        errors.append(BlockReasonRequired())

    comment = clean_multiline(raw_comment) or None
    if comment is not None and len(comment) > BLOCK_COMMENT_MAX_LENGTH:
        errors.append(BlockCommentTooLong(max_length=BLOCK_COMMENT_MAX_LENGTH))
    if reason == BlockReason.OTHER and comment is None:
        errors.append(BlockCommentRequired())

    if errors or reason is None:
        raise ValidationFailed(errors)
    return reason, comment


# Последнее решение по каждому из пользователей: {user_id: решение}.
# Один запрос DISTINCT ON для всего списка
async def find_latest_decisions(
    session: AsyncSession, user_ids: Sequence[uuid.UUID]
) -> dict[uuid.UUID, UserBlock]:
    if not user_ids:
        return {}
    decisions = await session.scalars(
        select(UserBlock)
        .ext(distinct_on(UserBlock.user_id))
        .where(UserBlock.user_id.in_(user_ids))
        .order_by(UserBlock.user_id, UserBlock.created_at.desc())
    )
    return {decision.user_id: decision for decision in decisions}


# Действующая блокировка: последнее решение, если это блокировка
def active_block(latest_decision: UserBlock | None) -> UserBlock | None:
    if latest_decision is None or latest_decision.action != UserBlockAction.BLOCKED:
        return None
    return latest_decision


async def find_active_block(session: AsyncSession, user_id: uuid.UUID) -> UserBlock | None:
    decisions = await find_latest_decisions(session, [user_id])
    return active_block(decisions.get(user_id))
