import uuid
from datetime import datetime
from enum import StrEnum

from sqlalchemy import String, false, func
from sqlalchemy.orm import Mapped, mapped_column
from uuid6 import uuid7

from app.core.database import Base
from app.modules.auth.domain.errors import AccountBlocked

# Длина email по стандарту: 64 символа до @ и 255 после
EMAIL_MAX_LENGTH = 320


class UserRole(StrEnum):
    SELLER = "seller"
    BUYER = "buyer"
    # Управление сайтом. При регистрации не выбирается — назначается вручную
    ADMIN = "admin"


# Роли, которые человек выбирает сам при регистрации. Остальные назначаются
# вручную: иначе админом стал бы любой, кто подделает форму
ROLES_AVAILABLE_AT_REGISTRATION = frozenset({UserRole.SELLER, UserRole.BUYER})


class UserStatus(StrEnum):
    ACTIVE = "active"
    BLOCKED = "blocked"


class User(Base):
    __tablename__ = "users"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid7)
    # Email хранится в нижнем регистре: Ivan@Mail.ru и ivan@mail.ru — один аккаунт
    email: Mapped[str] = mapped_column(String(EMAIL_MAX_LENGTH), unique=True)
    password_hash: Mapped[str]
    role: Mapped[UserRole]
    status: Mapped[UserStatus] = mapped_column(default=UserStatus.ACTIVE)
    is_email_verified: Mapped[bool] = mapped_column(server_default=false())
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        server_default=func.now(), onupdate=func.now()
    )


# Можно ли пользователю быть на сайте. Одно правило для формы входа
# и для проверки сессии на каждой странице
def ensure_user_can_sign_in(user: User) -> None:
    if user.status != UserStatus.ACTIVE:
        raise AccountBlocked()
