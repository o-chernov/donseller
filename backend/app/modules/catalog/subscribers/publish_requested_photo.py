"""Сообщение outbox содержит только id. Решение и состав читает каталог."""

import asyncio
import uuid

from celery import shared_task

from app.modules.catalog.features.publish_photo.service import publish_photo


@shared_task(name="catalog.publish_photo")
def publish_requested_photo(photo_id: str) -> None:
    asyncio.run(publish_photo(uuid.UUID(photo_id)))
