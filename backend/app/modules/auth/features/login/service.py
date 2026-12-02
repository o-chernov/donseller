import math
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.password_hashing import imitate_password_check, verify_password
from app.modules.auth.domain.email_address import normalize_email
from app.modules.auth.domain.errors import EmailInvalid, InvalidCredentials, TooManyAttempts
from app.modules.auth.domain.login_attempt import (
    LOGIN_ATTEMPTS_WINDOW,
    MAX_FAILED_LOGIN_ATTEMPTS,
    count_login_attempt,
    forget_login_attempts,
)
from app.modules.auth.domain.password_policy import PASSWORD_MAX_LENGTH, normalize_password
from app.modules.auth.domain.user import User, ensure_user_can_sign_in
from app.modules.auth.domain.user_session import revoke_session, start_session


# Вход по email и паролю. Возвращает ключ новой сессии, а сессию из прежней
# cookie этого браузера отзывает: новый вход заменяет старый.
# Порядок важен: счётчик попыток коммитится до проверки пароля, чтобы
# пережить ошибку; статус аккаунта проверяется только после верного пароля
async def log_in(
    session: AsyncSession,
    raw_email: str,
    raw_password: str,
    previous_session_token: str | None,
    now: datetime,
) -> str:
    try:
        email = normalize_email(raw_email)
    except EmailInvalid:
        raise InvalidCredentials() from None

    attempt_number, window_started_at = await count_login_attempt(session, email, now)
    await session.commit()
    if attempt_number > MAX_FAILED_LOGIN_ATTEMPTS:
        seconds_left = (window_started_at + LOGIN_ATTEMPTS_WINDOW - now).total_seconds()
        raise TooManyAttempts(retry_after_seconds=max(1, math.ceil(seconds_left)))

    password = normalize_password(raw_password)
    # Паролей длиннее 128 символов не бывает: такой даже не хешируем
    if len(password) > PASSWORD_MAX_LENGTH:
        raise InvalidCredentials()

    user = await session.scalar(select(User).where(User.email == email))
    if user is None:
        # Пользователя нет, но отвечаем так же долго, как при неверном пароле
        await imitate_password_check(password)
        raise InvalidCredentials()

    is_password_correct, updated_password_hash = await verify_password(
        password, user.password_hash
    )
    if not is_password_correct:
        raise InvalidCredentials()
    ensure_user_can_sign_in(user)

    # Хеш со старыми параметрами пересчитан — сохраняем новый
    if updated_password_hash is not None:
        user.password_hash = updated_password_hash
    await forget_login_attempts(session, email)
    if previous_session_token is not None:
        await revoke_session(session, previous_session_token, now)
    session_token = start_session(session, user.id, now)
    await session.commit()
    return session_token
