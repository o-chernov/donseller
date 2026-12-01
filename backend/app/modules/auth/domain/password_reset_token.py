import uuid
from datetime import datetime, timedelta

from sqlalchemy import ForeignKey, String, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column
from uuid6 import uuid7

from app.core.database import Base
from app.modules.auth.domain.secret_token import hash_secret_token, new_secret_token
from app.modules.auth.domain.user import User

# Ссылка для сброса пароля действует час
PASSWORD_RESET_TOKEN_LIFETIME = timedelta(hours=1)


# Ключ сброса пароля: одноразовый, с хранением и погашением.
# В базе — только sha256 ключа из ссылки
class PasswordResetToken(Base):
    __tablename__ = "password_reset_tokens"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid7)
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    expires_at: Mapped[datetime]
    used_at: Mapped[datetime | None]


# Создать ключ для письма. Возвращает ключ для ссылки. Не коммитит
def create_password_reset_token(session: AsyncSession, user_id: uuid.UUID, now: datetime) -> str:
    token = new_secret_token()
    session.add(
        PasswordResetToken(
            user_id=user_id,
            token_hash=hash_secret_token(token),
            expires_at=now + PASSWORD_RESET_TOKEN_LIFETIME,
        )
    )
    return token


# Пользователь действующего ключа (ключ не использован и не истёк)
async def find_password_reset_token_user(
    session: AsyncSession, token: str, now: datetime
) -> User | None:
    return await session.scalar(
        select(User)
        .join(PasswordResetToken, PasswordResetToken.user_id == User.id)
        .where(
            PasswordResetToken.token_hash == hash_secret_token(token),
            PasswordResetToken.used_at.is_(None),
            PasswordResetToken.expires_at > now,
        )
    )


# Погасить ключ одним запросом: отметить использованным, только если он ещё
# действует. Из двух одновременных попыток пройдёт одна. Возвращает id
# пользователя или None. Не коммитит
async def use_password_reset_token(
    session: AsyncSession, token: str, now: datetime
) -> uuid.UUID | None:
    return await session.scalar(
        update(PasswordResetToken)
        .where(
            PasswordResetToken.token_hash == hash_secret_token(token),
            PasswordResetToken.used_at.is_(None),
            PasswordResetToken.expires_at > now,
        )
        .values(used_at=now)
        .returning(PasswordResetToken.user_id)
    )


# Погасить остальные ключи пользователя: после смены пароля старые ссылки
# не действуют. Не коммитит
async def cancel_password_reset_tokens(
    session: AsyncSession, user_id: uuid.UUID, now: datetime
) -> None:
    await session.execute(
        update(PasswordResetToken)
        .where(PasswordResetToken.user_id == user_id, PasswordResetToken.used_at.is_(None))
        .values(used_at=now)
    )
