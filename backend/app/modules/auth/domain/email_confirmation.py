import uuid
from datetime import datetime, timedelta

from app.core.settings import settings
from app.core.signed_tokens import read_token, sign_token
from app.modules.auth.domain.errors import ConfirmationLinkInvalid

# Тип токена обязателен: токен из письма нельзя выдать за токен другого назначения
EMAIL_CONFIRMATION_TOKEN_TYPE = "email_confirmation"


# Подтверждение email повторяемо, поэтому токен — JWT без хранения в базе.
# В нём подтверждаемый адрес: если email у пользователя уже другой,
# ссылка не действует
def create_email_confirmation_token(user_id: uuid.UUID, email: str, now: datetime) -> str:
    return sign_token(
        EMAIL_CONFIRMATION_TOKEN_TYPE,
        {"sub": str(user_id), "email": email, "iat": now},
        now + timedelta(minutes=settings.EMAIL_TOKEN_TTL_MINUTES),
    )


# Разобрать токен из ссылки: подпись, срок, тип. Возвращает (id пользователя, email)
def read_email_confirmation_token(token: str) -> tuple[uuid.UUID, str]:
    try:
        payload, _ = read_token(
            token,
            EMAIL_CONFIRMATION_TOKEN_TYPE,
            required=("iat", "sub", "email"),
            leeway_seconds=settings.JWT_LEEWAY_SECONDS,
        )
        email = payload.get("email")
        if not isinstance(email, str):
            raise ConfirmationLinkInvalid()
        return uuid.UUID(payload["sub"]), email
    except ValueError:
        raise ConfirmationLinkInvalid() from None
