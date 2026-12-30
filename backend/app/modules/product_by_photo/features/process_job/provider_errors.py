"""Перевод HTTP-отказов в безопасные причины. Содержимое ответа не требуется."""

import math
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime

from app.modules.product_by_photo.domain.errors import FailureKind, ProviderUnavailable


def unavailable(status: int, retry_after: str | None, *, speech: bool = False) -> ProviderUnavailable:
    """Общую квоту и отзыв ключа нельзя обходить сменой модели.

    Отдельный сбой распознавания останавливает только голос. Ответ без
    подтверждённой области квоты считаем ограничением всего подключения.
    """
    if status in (401, 402, 403, 404):
        return ProviderUnavailable(FailureKind.CONFIGURATION)
    delay = _retry_seconds(retry_after)
    if status == 429:
        return ProviderUnavailable(FailureKind.QUOTA, delay)
    if status == 503 and not speech:
        return ProviderUnavailable(FailureKind.OUTAGE, delay)
    if status in (502, 504) and not speech:
        return ProviderUnavailable(FailureKind.CONNECTION, delay)
    return ProviderUnavailable(FailureKind.TECHNICAL, delay)


def _retry_seconds(header: str | None) -> int:
    """Учесть стандартный Retry-After в секундах или в формате HTTP-даты."""
    if not header:
        return 0
    if header.isascii() and header.isdecimal():
        return int(header) if len(header) <= 9 else 0
    try:
        until = parsedate_to_datetime(header)
        return max(0, math.ceil((until - datetime.now(UTC)).total_seconds()))
    except (TypeError, ValueError, OverflowError):
        return 0
