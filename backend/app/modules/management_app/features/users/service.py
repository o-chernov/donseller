import math
import uuid
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.auth.domain.user import (
    User,
    block_access,
    is_user_blocked,
    restore_access,
)
from app.modules.auth.domain.user_session import UserSession
from app.modules.management_app.domain.errors import UserNotFound
from app.modules.management_app.domain.user_block import (
    UserBlock,
    UserBlockAction,
    active_block,
    can_be_blocked,
    ensure_can_be_blocked,
    find_latest_decisions,
    parse_block_reason,
)

# Список растёт порциями по 50: «Показать ещё 50»
USERS_PORTION_SIZE = 50
# Больше миллиона строк за раз не показываем: такое число в адресе —
# опечатка или подбор, а базе слишком большой LIMIT не по силам
MAX_SHOWN_USERS = 1_000_000


@dataclass(frozen=True)
class UserRow:
    user: User
    # Самое позднее начало сессии: вход, регистрация, сброс или смена пароля
    last_sign_in_at: datetime | None
    is_blocked: bool
    # Действующая блокировка из журнала: причина и дата. Нет, если блокировки
    # нет или её поставили SQL-запросом
    block: UserBlock | None
    can_be_blocked: bool


@dataclass(frozen=True)
class UsersList:
    rows: list[UserRow]
    # Есть ли пользователи дальше — тогда нужна кнопка «Показать ещё 50»
    has_more: bool


# Сколько строк показать: кратно 50 и не меньше 50. Не число — 50
def normalize_shown(raw_shown: str | None) -> int:
    try:
        requested = int(raw_shown) if raw_shown else USERS_PORTION_SIZE
    except ValueError:
        return USERS_PORTION_SIZE
    requested = min(max(requested, USERS_PORTION_SIZE), MAX_SHOWN_USERS)
    return math.ceil(requested / USERS_PORTION_SIZE) * USERS_PORTION_SIZE


# Последние зарегистрированные, сначала новые. Три запроса: пользователи
# (на одного больше, чтобы понять, есть ли ещё), их последние входы
# и последние решения журнала — только для показанных
async def list_latest_users(session: AsyncSession, shown: int) -> UsersList:
    users = list(
        await session.scalars(
            select(User).order_by(User.created_at.desc(), User.id.desc()).limit(shown + 1)
        )
    )
    has_more = len(users) > shown
    users = users[:shown]
    user_ids = [user.id for user in users]

    last_sign_ins: dict[uuid.UUID, datetime] = {}
    if user_ids:
        rows = await session.execute(
            select(UserSession.user_id, func.max(UserSession.created_at))
            .where(UserSession.user_id.in_(user_ids))
            .group_by(UserSession.user_id)
        )
        last_sign_ins = {user_id: signed_in_at for user_id, signed_in_at in rows}
    decisions = await find_latest_decisions(session, user_ids)

    return UsersList(
        rows=[
            UserRow(
                user=user,
                last_sign_in_at=last_sign_ins.get(user.id),
                is_blocked=is_user_blocked(user),
                block=active_block(decisions.get(user.id)),
                can_be_blocked=can_be_blocked(user),
            )
            for user in users
        ],
        has_more=has_more,
    )


# Строка пользователя заблокирована до конца транзакции: два админа
# не запишут два решения сразу
async def _lock_user(session: AsyncSession, user_id: uuid.UUID) -> User:
    user = await session.get(User, user_id, with_for_update=True)
    if user is None:
        raise UserNotFound()
    return user


# Заблокировать: запись в журнал и статус (правило auth) — в одной транзакции,
# поэтому они не расходятся. Уже заблокированного не трогаем: повторное
# нажатие ничего не меняет
async def block_user(
    session: AsyncSession, admin: User, user_id: uuid.UUID, raw_reason: str, raw_comment: str
) -> None:
    reason, comment = parse_block_reason(raw_reason, raw_comment)
    user = await _lock_user(session, user_id)
    ensure_can_be_blocked(user)
    if is_user_blocked(user):
        return

    session.add(
        UserBlock(
            user_id=user.id,
            action=UserBlockAction.BLOCKED,
            reason=reason,
            comment=comment,
            admin_id=admin.id,
        )
    )
    block_access(user)
    await session.commit()


# Разблокировать: запись в журнал и статус — в одной транзакции.
# Незаблокированного не трогаем
async def unblock_user(session: AsyncSession, admin: User, user_id: uuid.UUID) -> None:
    user = await _lock_user(session, user_id)
    if not is_user_blocked(user):
        return

    session.add(UserBlock(user_id=user.id, action=UserBlockAction.UNBLOCKED, admin_id=admin.id))
    restore_access(user)
    await session.commit()
