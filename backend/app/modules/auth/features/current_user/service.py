from dataclasses import dataclass
from datetime import datetime

from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.auth.domain.errors import AccountBlocked
from app.modules.auth.domain.user import User, ensure_user_can_sign_in
from app.modules.auth.domain.user_session import extend_session_if_due, find_active_session


@dataclass(frozen=True)
class SignedInUser:
    user: User
    # Сессию продлили — нужно обновить и cookie
    session_extended: bool


# Кто вошёл по ключу из cookie. None — сессии нет, она истекла или отозвана,
# либо пользователь заблокирован. Раз в сутки продлевает сессию до 30 дней
# и тогда сама закрывает транзакцию
async def find_signed_in_user(
    session: AsyncSession, token: str, now: datetime
) -> SignedInUser | None:
    found = await find_active_session(session, token, now)
    if found is None:
        return None

    user_session, user = found
    try:
        ensure_user_can_sign_in(user)
    except AccountBlocked:
        return None

    session_extended = extend_session_if_due(user_session, now)
    if session_extended:
        await session.commit()
    return SignedInUser(user=user, session_extended=session_extended)
