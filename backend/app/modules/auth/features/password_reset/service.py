import asyncio
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.outbox import add_event
from app.core.password_hashing import hash_password
from app.core.rate_limit import InMemoryRateLimiter
from app.modules.auth.domain.email_address import normalize_email
from app.modules.auth.domain.errors import EmailInvalid, PasswordResetLinkInvalid
from app.modules.auth.domain.events import AuthEvent
from app.modules.auth.domain.password_change_request import cancel_password_changes
from app.modules.auth.domain.password_policy import check_new_password, normalize_password
from app.modules.auth.domain.password_reset_token import (
    cancel_password_reset_tokens,
    find_password_reset_token_user,
    use_password_reset_token,
)
from app.modules.auth.domain.user import User
from app.modules.auth.domain.user_session import (
    revoke_all_sessions,
    revoke_session,
    start_session,
)

# На один email — не больше 3 писем со ссылкой в час: почту человека
# не завалят письмами, даже меняя IP
PASSWORD_RESET_EMAILS_PER_ADDRESS = InMemoryRateLimiter(max_attempts=3, window_seconds=60 * 60)


# Запрос сброса пароля. Ответ на сайте всегда один, поэтому по нему нельзя
# понять, зарегистрирован ли email. Письмо (через событие) уходит каждому
# существующему пользователю, и заблокированному тоже: иначе, забыв пароль,
# он не сможет войти и узнать причину блокировки
async def request_password_reset(session: AsyncSession, raw_email: str) -> None:
    try:
        email = normalize_email(raw_email)
    except EmailInvalid:
        return
    if PASSWORD_RESET_EMAILS_PER_ADDRESS.hit(email) is not None:
        return

    user = await session.scalar(select(User).where(User.email == email))
    if user is None:
        return
    add_event(session, AuthEvent.PASSWORD_RESET_REQUESTED, {"user_id": str(user.id)})
    await session.commit()


# Ссылка из письма ещё действует (ключ не использован и не истёк)
async def check_password_reset_link(session: AsyncSession, token: str, now: datetime) -> None:
    if not token or await find_password_reset_token_user(session, token, now) is None:
        raise PasswordResetLinkInvalid()


# Новый пароль по ссылке. Сначала проверяется пароль, потом одним запросом
# гасится ключ. Гаснут остальные ключи, незавершённые смены пароля из кабинета,
# все сессии пользователя и сессия из прежней cookie этого браузера (она может
# быть чужой); email считается подтверждённым — ссылка пришла на эту почту.
# Возвращает ключ новой сессии
async def reset_password(
    session: AsyncSession,
    token: str,
    raw_password: str,
    previous_session_token: str | None,
    now: datetime,
) -> str:
    user = await find_password_reset_token_user(session, token, now) if token else None
    if user is None:
        raise PasswordResetLinkInvalid()

    password = normalize_password(raw_password)
    await asyncio.to_thread(check_new_password, password, user.email)
    if await use_password_reset_token(session, token, now) is None:
        raise PasswordResetLinkInvalid()

    user.password_hash = await hash_password(password)
    user.is_email_verified = True
    await cancel_password_reset_tokens(session, user.id, now)
    await cancel_password_changes(session, user.id, now)
    await revoke_all_sessions(session, user.id, now)
    if previous_session_token is not None:
        await revoke_session(session, previous_session_token, now)
    add_event(session, AuthEvent.PASSWORD_CHANGED, {"user_id": str(user.id)})
    session_token = start_session(session, user.id, now)
    await session.commit()
    return session_token
