import asyncio
from datetime import datetime

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.outbox import add_event
from app.core.password_hashing import hash_password, verify_password
from app.core.rate_limit import InMemoryRateLimiter
from app.modules.auth.domain.errors import (
    CurrentPasswordInvalid,
    PasswordChangeCodeInvalid,
    PasswordChangeExpired,
    TooManyAttempts,
)
from app.modules.auth.domain.events import AuthEvent
from app.modules.auth.domain.password_change_request import (
    MAX_CODE_ATTEMPTS,
    cancel_password_changes,
    count_code_attempt,
    find_pending_password_change,
    is_confirmation_code_correct,
    restart_password_change_code,
    start_password_change,
    use_password_change,
)
from app.modules.auth.domain.password_policy import (
    PASSWORD_MAX_LENGTH,
    check_new_password,
    normalize_password,
)
from app.modules.auth.domain.password_reset_token import cancel_password_reset_tokens
from app.modules.auth.domain.user import User
from app.modules.auth.domain.user_session import revoke_all_sessions, start_session

# Проверок текущего пароля — не больше 10 за 15 минут на пользователя:
# форма смены пароля не должна стать способом подобрать пароль
CURRENT_PASSWORD_CHECKS_PER_USER = InMemoryRateLimiter(max_attempts=10, window_seconds=15 * 60)
# Повторных кодов — не больше 3 за 15 минут: почту не завалят письмами
CODE_RESENDS_PER_USER = InMemoryRateLimiter(max_attempts=3, window_seconds=15 * 60)


# Шаг 1: текущий и новый пароль. Если оба в порядке — запрос на смену
# и событие, по которому подписчик пришлёт код на почту
async def request_password_change(
    session: AsyncSession,
    user: User,
    raw_current_password: str,
    raw_new_password: str,
    now: datetime,
) -> None:
    retry_after_seconds = CURRENT_PASSWORD_CHECKS_PER_USER.hit(str(user.id))
    if retry_after_seconds is not None:
        raise TooManyAttempts(retry_after_seconds=retry_after_seconds)

    current_password = normalize_password(raw_current_password)
    # Паролей длиннее 128 символов не бывает: такой даже не хешируем
    if len(current_password) > PASSWORD_MAX_LENGTH:
        raise CurrentPasswordInvalid()
    is_current_password_correct, _ = await verify_password(current_password, user.password_hash)
    if not is_current_password_correct:
        raise CurrentPasswordInvalid()

    new_password = normalize_password(raw_new_password)
    # Первая проверка грузит список популярных паролей — не в основном потоке
    await asyncio.to_thread(check_new_password, new_password, user.email)

    change_request = await start_password_change(
        session, user.id, await hash_password(new_password), now
    )
    add_event(session, AuthEvent.PASSWORD_CHANGE_REQUESTED, {"request_id": str(change_request.id)})
    await session.commit()


# Есть ли незавершённая смена — страница ввода кода без неё не нужна
async def has_pending_password_change(session: AsyncSession, user: User, now: datetime) -> bool:
    return await find_pending_password_change(session, user.id, now) is not None


# Шаг 2: код из письма. Попытка засчитывается и коммитится до проверки кода.
# Верный код — новый пароль; гаснут ссылки сброса и другие смены, все сессии
# отзываются, а этому браузеру выдаётся новая. Возвращает ключ новой сессии
async def confirm_password_change(
    session: AsyncSession, user: User, raw_code: str, now: datetime
) -> str:
    change_request = await find_pending_password_change(session, user.id, now)
    if change_request is None:
        raise PasswordChangeExpired()

    attempt_number = await count_code_attempt(session, change_request.id)
    await session.commit()
    if attempt_number > MAX_CODE_ATTEMPTS:
        raise PasswordChangeExpired()
    if not is_confirmation_code_correct(change_request, raw_code.strip()):
        attempts_left = MAX_CODE_ATTEMPTS - attempt_number
        if attempts_left == 0:
            raise PasswordChangeExpired()
        raise PasswordChangeCodeInvalid(attempts_left=attempts_left)
    if not await use_password_change(session, change_request.id, now):
        raise PasswordChangeExpired()

    user.password_hash = change_request.new_password_hash
    await cancel_password_changes(session, user.id, now)
    await cancel_password_reset_tokens(session, user.id, now)
    await revoke_all_sessions(session, user.id, now)
    add_event(session, AuthEvent.PASSWORD_CHANGED, {"user_id": str(user.id)})
    session_token = start_session(session, user.id, now)
    await session.commit()
    return session_token


# Прислать новый код: прежний перестаёт действовать, срок и попытки
# начинаются заново
async def resend_password_change_code(session: AsyncSession, user: User, now: datetime) -> None:
    retry_after_seconds = CODE_RESENDS_PER_USER.hit(str(user.id))
    if retry_after_seconds is not None:
        raise TooManyAttempts(retry_after_seconds=retry_after_seconds)

    change_request = await find_pending_password_change(session, user.id, now)
    if change_request is None:
        raise PasswordChangeExpired()
    restart_password_change_code(change_request, now)
    add_event(session, AuthEvent.PASSWORD_CHANGE_REQUESTED, {"request_id": str(change_request.id)})
    await session.commit()
