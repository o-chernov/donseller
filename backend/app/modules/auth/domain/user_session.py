import uuid
from datetime import datetime, timedelta

from sqlalchemy import ForeignKey, String, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column
from uuid6 import uuid7

from app.core.database import Base
from app.modules.auth.domain.secret_token import hash_secret_token, new_secret_token
from app.modules.auth.domain.user import User

# Вход помнится 30 дней с последнего захода. Срок продлевается не чаще
# раза в сутки, чтобы не писать в базу на каждый запрос
SESSION_LIFETIME = timedelta(days=30)
SESSION_EXTENSION_INTERVAL = timedelta(days=1)


class UserSession(Base):
    __tablename__ = "user_sessions"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid7)
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    # Только sha256 ключа: утечка базы не даёт войти чужими сессиями
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    expires_at: Mapped[datetime]
    revoked_at: Mapped[datetime | None]


# Начать сессию. При каждом входе ключ новый, поэтому подсунуть человеку
# заранее известную сессию нельзя. Возвращает ключ для cookie.
# Не коммитит: транзакцию закрывает сервис
def start_session(session: AsyncSession, user_id: uuid.UUID, now: datetime) -> str:
    token = new_secret_token()
    session.add(
        UserSession(
            user_id=user_id,
            token_hash=hash_secret_token(token),
            expires_at=now + SESSION_LIFETIME,
        )
    )
    return token


# Действующая сессия по ключу из cookie (не отозвана, не истекла) и её пользователь
async def find_active_session(
    session: AsyncSession, token: str, now: datetime
) -> tuple[UserSession, User] | None:
    row = (
        await session.execute(
            select(UserSession, User)
            .join(User, User.id == UserSession.user_id)
            .where(
                UserSession.token_hash == hash_secret_token(token),
                UserSession.revoked_at.is_(None),
                UserSession.expires_at > now,
            )
        )
    ).first()
    if row is None:
        return None
    return row[0], row[1]


# Продлить срок до 30 дней от сейчас, если с прошлого продления прошли сутки.
# True — продлили, тогда нужно обновить и cookie. Не коммитит
def extend_session_if_due(user_session: UserSession, now: datetime) -> bool:
    if user_session.expires_at - now > SESSION_LIFETIME - SESSION_EXTENSION_INTERVAL:
        return False
    user_session.expires_at = now + SESSION_LIFETIME
    return True


# Отозвать сессию по ключу. Повторный вызов ничего не меняет. Не коммитит
async def revoke_session(session: AsyncSession, token: str, now: datetime) -> None:
    await session.execute(
        update(UserSession)
        .where(
            UserSession.token_hash == hash_secret_token(token),
            UserSession.revoked_at.is_(None),
        )
        .values(revoked_at=now)
    )


# Отозвать все сессии пользователя (после сброса пароля). Не коммитит
async def revoke_all_sessions(session: AsyncSession, user_id: uuid.UUID, now: datetime) -> None:
    await session.execute(
        update(UserSession)
        .where(UserSession.user_id == user_id, UserSession.revoked_at.is_(None))
        .values(revoked_at=now)
    )
