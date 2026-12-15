"""Подпись и проверка целевых токенов. Состав полей определяет вызывающий сценарий."""

from datetime import UTC, datetime
from typing import Any

import jwt

from app.core.settings import settings


class InvalidSignedToken(ValueError):
    """Отсутствует обязательное поле, неверны подпись, срок или назначение."""


def sign_token(purpose: str, fields: dict[str, Any], expires_at: datetime) -> str:
    return jwt.encode(
        {**fields, "type": purpose, "exp": expires_at},
        settings.SECRET_KEY,
        algorithm=settings.ALGORITHM,
    )


def read_token(
    token: str,
    purpose: str,
    *,
    required: tuple[str, ...],
    now: datetime | None = None,
    leeway_seconds: int = 0,
) -> tuple[dict[str, Any], datetime]:
    """Вернуть проверенные поля и срок, не раскрывая токен в ошибке.

    Обычно срок проверяет библиотека. Для операции с фиксированным моментом
    UTC сравниваем с ним, чтобы форма и погашение имели одну границу срока.
    """
    try:
        fields = jwt.decode(
            token,
            settings.SECRET_KEY,
            algorithms=[settings.ALGORITHM],
            options={"require": ["type", "exp", *required], "verify_exp": now is None},
            leeway=leeway_seconds,
        )
        expires_at = datetime.fromtimestamp(fields["exp"], UTC)
    except (jwt.PyJWTError, ValueError, TypeError, OverflowError, OSError, RecursionError):
        raise InvalidSignedToken() from None
    if fields["type"] != purpose or (now is not None and expires_at <= now):
        raise InvalidSignedToken()
    return fields, expires_at
