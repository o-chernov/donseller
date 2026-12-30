"""Подпись сессии формы. Повтор одного действия привязан к продавцу, точке и сроку."""

import uuid
from datetime import datetime

from app.core.signed_tokens import read_token, sign_token
from app.modules.product_by_photo.domain.errors import ActionExpired
from app.modules.product_by_photo.domain.job import ACTION_LIFETIME

PURPOSE = "product_assistance"


def issue_assistance_action(seller_id: uuid.UUID, point_id: uuid.UUID, now: datetime) -> str:
    """Выдать форме короткоживущую подпись без обращения к БД и данных карточки."""
    return sign_token(
        PURPOSE, {"seller": str(seller_id), "point": str(point_id), "jti": str(uuid.uuid4())},
        now + ACTION_LIFETIME,
    )


def action_key(
    token: str, seller_id: uuid.UUID, point_id: uuid.UUID, request_key: uuid.UUID, now: datetime
) -> uuid.UUID:
    """Отдельное пространство ключей для каждой подписанной формы.

    Новый осознанный запуск берёт новый request_key, повтор сохраняет оба значения.
    """
    try:
        data, _ = read_token(token, PURPOSE, required=("seller", "point", "jti"), now=now)
        if data["seller"] != str(seller_id) or data["point"] != str(point_id):
            raise ActionExpired()
        return uuid.uuid5(uuid.UUID(data["jti"]), str(request_key))
    except (ValueError, TypeError, AttributeError):
        raise ActionExpired() from None
