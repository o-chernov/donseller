import asyncio
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from uuid6 import uuid7

from app.core.errors import AppError, ValidationFailed
from app.core.outbox import add_event
from app.core.password_hashing import hash_password
from app.modules.auth.domain.email_address import normalize_email
from app.modules.auth.domain.errors import ConsentRequired, EmailTaken, RoleRequired
from app.modules.auth.domain.events import AuthEvent
from app.modules.auth.domain.password_policy import check_new_password, normalize_password
from app.modules.auth.domain.personal_data_consent import (
    PRIVACY_POLICY_EDITION,
    PersonalDataConsent,
)
from app.modules.auth.domain.user import ROLES_AVAILABLE_AT_REGISTRATION, User, UserRole
from app.modules.auth.domain.user_session import revoke_session, start_session


# Регистрация: проверить все поля сразу, создать пользователя, записать
# согласие и событие для письма с подтверждением, начать сессию.
# Сессия из прежней cookie этого браузера отзывается: новый вход заменяет старый.
# Возвращает ключ новой сессии
async def register_user(
    session: AsyncSession,
    raw_email: str,
    raw_password: str,
    raw_role: str,
    consent_given: bool,
    previous_session_token: str | None,
    now: datetime,
) -> str:
    errors: list[AppError] = []

    email: str | None = None
    try:
        email = normalize_email(raw_email)
    except AppError as error:
        errors.append(error)

    password = normalize_password(raw_password)
    try:
        # Первая проверка грузит список популярных паролей — не в основном потоке
        await asyncio.to_thread(check_new_password, password, email)
    except AppError as error:
        errors.append(error)

    role = _parse_role(raw_role)
    if role is None:
        errors.append(RoleRequired())
    if not consent_given:
        errors.append(ConsentRequired())
    if errors or email is None or role is None:
        raise ValidationFailed(errors)

    if await session.scalar(select(User.id).where(User.email == email)) is not None:
        raise EmailTaken()

    user = User(id=uuid7(), email=email, password_hash=await hash_password(password), role=role)
    session.add(user)
    try:
        await session.flush()
    except IntegrityError:
        # Тот же email успели зарегистрировать параллельно: сработал UNIQUE в базе
        await session.rollback()
        raise EmailTaken() from None

    session.add(PersonalDataConsent(user_id=user.id, policy_edition=PRIVACY_POLICY_EDITION))
    add_event(session, AuthEvent.USER_REGISTERED, {"user_id": str(user.id)})
    if previous_session_token is not None:
        await revoke_session(session, previous_session_token, now)
    session_token = start_session(session, user.id, now)
    await session.commit()
    return session_token


# Роль из формы. admin и другие служебные роли сюда не проходят:
# для регистрации они такая же ошибка, как пустое поле
def _parse_role(raw_role: str) -> UserRole | None:
    try:
        role = UserRole(raw_role)
    except ValueError:
        return None
    return role if role in ROLES_AVAILABLE_AT_REGISTRATION else None
