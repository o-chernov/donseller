import hashlib
import hmac
import secrets
import uuid
from datetime import datetime, timedelta

from sqlalchemy import ForeignKey, String, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column
from uuid6 import uuid7

from app.core.database import Base
from app.core.settings import settings

# Код из письма: 6 цифр, действует 15 минут, после 5 неверных вводов сгорает.
# За 15 минут можно получить 4 кода (первый и 3 повторных), то есть
# 20 попыток: шанс угадать — около 1 из 50 000
CODE_DIGITS = 6
PASSWORD_CHANGE_CODE_LIFETIME = timedelta(minutes=15)
MAX_CODE_ATTEMPTS = 5


# Запрос на смену пароля из кабинета. Новый пароль уже проверен и хранится
# хешем — он применится, когда человек введёт код из письма. Код придумывает
# подписчик, который шлёт письмо, поэтому до отправки code_hash пустой
class PasswordChangeRequest(Base):
    __tablename__ = "password_change_requests"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid7)
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    new_password_hash: Mapped[str]
    code_hash: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    expires_at: Mapped[datetime]
    # Сколько раз вводили код. Считается до проверки, поэтому включая верный ввод
    code_attempts: Mapped[int] = mapped_column(default=0)
    used_at: Mapped[datetime | None]


# Новый код из 6 цифр. secrets — криптостойкий генератор случайных чисел
def new_confirmation_code() -> str:
    return f"{secrets.randbelow(10**CODE_DIGITS):0{CODE_DIGITS}d}"


# Хеш кода для базы: HMAC с секретным ключом приложения и id запроса.
# Простой sha256 от 6 цифр по утёкшей базе перебирается за секунды,
# а без ключа HMAC не перебрать
def hash_confirmation_code(request_id: uuid.UUID, code: str) -> str:
    message = f"password-change:{request_id}:{code}".encode()
    return hmac.new(settings.SECRET_KEY.encode(), message, hashlib.sha256).hexdigest()


# Верен ли код. Сравнение за одинаковое время: по времени ответа
# не понять, сколько символов совпало
def is_confirmation_code_correct(change_request: PasswordChangeRequest, code: str) -> bool:
    if change_request.code_hash is None:
        return False
    return hmac.compare_digest(
        hash_confirmation_code(change_request.id, code), change_request.code_hash
    )


# Начать смену пароля. Прежние незавершённые запросы гаснут — действует
# только последний. Не коммитит
async def start_password_change(
    session: AsyncSession, user_id: uuid.UUID, new_password_hash: str, now: datetime
) -> PasswordChangeRequest:
    await cancel_password_changes(session, user_id, now)
    change_request = PasswordChangeRequest(
        id=uuid7(),
        user_id=user_id,
        new_password_hash=new_password_hash,
        expires_at=now + PASSWORD_CHANGE_CODE_LIFETIME,
    )
    session.add(change_request)
    return change_request


# Действующий запрос пользователя: не использован и не истёк
async def find_pending_password_change(
    session: AsyncSession, user_id: uuid.UUID, now: datetime
) -> PasswordChangeRequest | None:
    return await session.scalar(
        select(PasswordChangeRequest)
        .where(
            PasswordChangeRequest.user_id == user_id,
            PasswordChangeRequest.used_at.is_(None),
            PasswordChangeRequest.expires_at > now,
        )
        .order_by(PasswordChangeRequest.id.desc())
        .limit(1)
    )


# Засчитать ввод кода одним запросом. Возвращает номер попытки.
# Коммитит сервис — до проверки кода, чтобы попытка не потерялась при ошибке
async def count_code_attempt(session: AsyncSession, request_id: uuid.UUID) -> int:
    attempt_number = await session.scalar(
        update(PasswordChangeRequest)
        .where(PasswordChangeRequest.id == request_id)
        .values(code_attempts=PasswordChangeRequest.code_attempts + 1)
        .returning(PasswordChangeRequest.code_attempts)
    )
    return attempt_number or 0


# Новый код вместо прежнего: срок и попытки начинаются заново, хеш прежнего
# кода стирается. Новый хеш запишет подписчик. Не коммитит
def restart_password_change_code(change_request: PasswordChangeRequest, now: datetime) -> None:
    change_request.code_hash = None
    change_request.code_attempts = 0
    change_request.expires_at = now + PASSWORD_CHANGE_CODE_LIFETIME


# Погасить запрос одним запросом, только если он ещё действует.
# Из двух одновременных верных вводов пройдёт один. Не коммитит
async def use_password_change(session: AsyncSession, request_id: uuid.UUID, now: datetime) -> bool:
    used_request_id = await session.scalar(
        update(PasswordChangeRequest)
        .where(
            PasswordChangeRequest.id == request_id,
            PasswordChangeRequest.used_at.is_(None),
            PasswordChangeRequest.expires_at > now,
        )
        .values(used_at=now)
        .returning(PasswordChangeRequest.id)
    )
    return used_request_id is not None


# Погасить все незавершённые запросы пользователя: после смены или сброса
# пароля старые коды не действуют. Не коммитит
async def cancel_password_changes(session: AsyncSession, user_id: uuid.UUID, now: datetime) -> None:
    await session.execute(
        update(PasswordChangeRequest)
        .where(PasswordChangeRequest.user_id == user_id, PasswordChangeRequest.used_at.is_(None))
        .values(used_at=now)
    )
