"""Общий помощник веб-входов сайта и кабинета продавца."""

import uuid

from app.core.settings import settings
from app.modules.catalog.domain.opinion_settings import ReviewModels
from app.modules.catalog.features.review_product.compatible_reviewer import review_models


def available_review_models() -> ReviewModels:
    """Готовность проверяем локально. Страница очереди не обращается к модели."""
    return review_models()


def storefront_url(slug: str, *, product_id: uuid.UUID | None = None) -> str:
    """Собрать абсолютный публичный адрес точки или товара для QR, canonical и передачи.

    Использовать FRONTEND_URL и проверенный текущий slug из результата сервиса.
    Не включать Host запроса, параметры выдачи, предпросмотра или данные владельца.
    """
    base = f"{settings.FRONTEND_URL.rstrip('/')}/{slug}"
    return f"{base}/products/{product_id}" if product_id is not None else base
