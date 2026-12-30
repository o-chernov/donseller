"""В событии и задаче Celery есть только id второго мнения."""

import uuid

from celery import shared_task

from app.core.file_storage import get_file_storage
from app.modules.catalog.features.review_product.compatible_reviewer import get_reviewer, review_models
from app.modules.catalog.features.review_product.service import process_opinion


@shared_task(name="catalog.review_requested_product")
def review_requested_product(opinion_id: str) -> None:
    process_opinion(
        uuid.UUID(opinion_id), available=review_models, reviewer_for=get_reviewer,
        read_file=lambda key, limit: get_file_storage().read(key, limit),
    )
