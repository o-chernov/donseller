import uuid
from datetime import datetime
from enum import StrEnum

from sqlalchemy import ColumnElement, String, false, func
from sqlalchemy.orm import Mapped, mapped_column
from uuid6 import uuid7

from app.core.database import Base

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
    # Индекс — для списка пользователей «сначала новые»
    created_at: Mapped[datetime] = mapped_column(server_default=func.now(), index=True)
    updated_at: Mapped[datetime] = mapped_column(
        server_default=func.now(), onupdate=func.now()
    )


# Заблокирован ли пользователь. Заблокированный входит и выходит, видит
# причину блокировки, а разделы кабинета ему закрыты. Одно правило
# для всех проверок
def is_user_blocked(user: User) -> bool:
    return user.status == UserStatus.BLOCKED


# То же правило для запросов к базе: условие «пользователь не заблокирован».
# Нужно, например, очереди проверки — записи заблокированных в неё не попадают
def not_blocked_condition() -> ColumnElement[bool]:
    return User.status != UserStatus.BLOCKED


# Закрыть пользователю доступ к сайту. Кто, когда и почему блокирует,
# решает модуль управления: он вызывает это правило в своей транзакции
# и сам её коммитит
def block_access(user: User) -> None:
    user.status = UserStatus.BLOCKED


# Вернуть доступ. Транзакцию закрывает вызвавший сервис
def restore_access(user: User) -> None:
    user.status = UserStatus.ACTIVE
