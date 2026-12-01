import uuid
from datetime import datetime, timedelta

import jwt

from app.core.settings import settings
from app.modules.auth.domain.errors import ConfirmationLinkInvalid

# Тип токена обязателен: токен из письма нельзя выдать за токен другого назначения
EMAIL_CONFIRMATION_TOKEN_TYPE = "email_confirmation"


# Подтверждение email повторяемо, поэтому токен — JWT без хранения в базе.
# В нём подтверждаемый адрес: если email у пользователя уже другой,
# ссылка не действует
def create_email_confirmation_token(user_id: uuid.UUID, email: str, now: datetime) -> str:
    payload = {
        "type": EMAIL_CONFIRMATION_TOKEN_TYPE,
        "sub": str(user_id),
        "email": email,
        "iat": now,
        "exp": now + timedelta(minutes=settings.EMAIL_TOKEN_TTL_MINUTES),
    }
    return jwt.encode(payload, settings.SECRET_KEY, algorithm=settings.ALGORITHM)


# Разобрать токен из ссылки: подпись, срок, тип. Возвращает (id пользователя, email)
def read_email_confirmation_token(token: str) -> tuple[uuid.UUID, str]:
    try:
        payload = jwt.decode(
            token,
            settings.SECRET_KEY,
            algorithms=[settings.ALGORITHM],
            leeway=settings.JWT_LEEWAY_SECONDS,
            options={"require": ["exp", "iat", "sub"]},
        )
        if payload.get("type") != EMAIL_CONFIRMATION_TOKEN_TYPE:
            raise ConfirmationLinkInvalid()
        email = payload.get("email")
        if not isinstance(email, str):
            raise ConfirmationLinkInvalid()
        return uuid.UUID(payload["sub"]), email
    except (jwt.PyJWTError, ValueError):
        raise ConfirmationLinkInvalid() from None
