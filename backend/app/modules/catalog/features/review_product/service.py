"""Обработка запроса администратора. У воркера нет операции одобрения или отказа."""

import asyncio
import uuid
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime

from app.core.ai_models import ModelKey
from app.core.database import worker_session
from app.core.errors import AppError
from app.core.file_storage import FileStorageError
from app.modules.catalog.domain.opinion_settings import ReviewModels, opinion_settings
from app.modules.catalog.domain.product import product_moderated_content
from app.modules.catalog.domain.product_opinion import OpinionState, ProductOpinion, verify_attempt
from app.modules.catalog.domain.product_reviewer import (
    TEXT_FIELDS,
    Opinion,
    ProductReviewer,
    ReviewRequest,
    validate_opinion,
)
from app.modules.photos.domain.photo import MAX_COPY_BYTES, PhotoSize
from app.modules.photos.domain.photo_copy import PhotoCopy, find_photo_copies


@dataclass(frozen=True)
class ReviewMaterials:
    model: ModelKey
    fields: dict[str, str] = field(repr=False)
    copies: tuple[PhotoCopy, ...] = field(repr=False)


async def advance_opinion(
    opinion_id: uuid.UUID, models: ReviewModels, expected: OpinionState,
    *, answer: Opinion | None = None, failed: bool = False,
) -> ReviewMaterials | bool:
    """Зафиксировать единственный переход, не удерживая соединение на время сети.

    Загрузка резервирует попытку. Только переход в running списывает вызов.
    После сбоя или потери ответа второй платный вызов для этой редакции невозможен.
    """
    async with worker_session() as session, session.begin():
        settings = await opinion_settings(session, lock=True)
        job = await session.get(ProductOpinion, opinion_id, with_for_update=True)
        if not job or job.state != expected:
            return False
        if failed:
            job.state = OpinionState.FAILED
            return False
        try:
            product = await verify_attempt(session, job, settings, models)
        except AppError:
            job.state = OpinionState.STALE
            return False
        if expected == OpinionState.PENDING:
            ids = [link.photo_id for link in product.photo_links]
            copies = await find_photo_copies(session, ids, PhotoSize.LARGE, MAX_COPY_BYTES)
            content = product_moderated_content(product)
            fields = {key: content[key] for key in TEXT_FIELDS if content[key]}
            job.state = OpinionState.LOADING
            return ReviewMaterials(job.model, fields, copies)
        if expected == OpinionState.LOADING:
            job.state = OpinionState.RUNNING
            job.started_at = datetime.now(UTC)
        elif expected == OpinionState.RUNNING and answer:
            job.recommendation = answer.recommendation
            job.signals = [asdict(signal) for signal in answer.signals]
            job.state = OpinionState.READY
        else:
            raise ValueError("Недопустимый этап проверки")
        return True


def process_opinion(
    opinion_id: uuid.UUID, *, available: Callable[[], ReviewModels],
    reviewer_for: Callable[[ModelKey], ProductReviewer], read_file: Callable[[str, int], bytes],
) -> None:
    """Не передавать ссылки или неполный набор. Прочитать и проверить доступ до списания."""
    materials = asyncio.run(advance_opinion(opinion_id, available(), OpinionState.PENDING))
    if not isinstance(materials, ReviewMaterials):
        return
    try:
        photos = tuple(copy.read(read_file, MAX_COPY_BYTES) for copy in materials.copies)
        if any(not photo or len(photo) > MAX_COPY_BYTES for photo in photos):
            raise FileStorageError("Нет полной копии фотографии")
        reviewer = reviewer_for(materials.model)
    except (FileStorageError, AppError):
        asyncio.run(advance_opinion(opinion_id, available(), OpinionState.LOADING, failed=True))
        return
    request = ReviewRequest(materials.fields, photos)
    if not asyncio.run(advance_opinion(opinion_id, available(), OpinionState.LOADING)):
        return
    try:
        answer = reviewer.review(request)
        validate_opinion(answer, request)
    except Exception:  # noqa: BLE001 — не отправлять содержимое ответа и исключение клиента в журнал Celery.
        asyncio.run(advance_opinion(opinion_id, available(), OpinionState.RUNNING, failed=True))
        return
    asyncio.run(advance_opinion(opinion_id, available(), OpinionState.RUNNING, answer=answer))
