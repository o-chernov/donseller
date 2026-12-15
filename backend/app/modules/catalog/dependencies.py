"""Общий помощник веб-входов сайта и кабинета продавца."""

import uuid

from app.core.settings import settings


def storefront_url(slug: str, *, product_id: uuid.UUID | None = None) -> str:
    """Собрать абсолютный публичный адрес точки или товара для QR, canonical и передачи.

    Использовать FRONTEND_URL и проверенный текущий slug из результата сервиса.
    Не включать Host запроса, параметры выдачи, предпросмотра или данные владельца.
    """
    base = f"{settings.FRONTEND_URL.rstrip('/')}/{slug}"
    return f"{base}/products/{product_id}" if product_id is not None else base
