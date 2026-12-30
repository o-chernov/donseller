"""Сборка обработчика задания. В очереди только id, клиенты создаются по требованию."""

import uuid

from celery import shared_task

from app.core.file_storage import get_file_storage
from app.modules.product_by_photo.dependencies import get_describer, get_transcriber
from app.modules.product_by_photo.features.process_job.service import process_job


@shared_task(name="product_by_photo.process_requested_job")
def process_requested_job(job_id: str) -> None:
    """Без повторов внешнего запроса. Повторную доставку отсекает захват в БД."""
    process_job(
        uuid.UUID(job_id), get_describer=get_describer, get_transcriber=get_transcriber,
        read_file=lambda key, limit: get_file_storage().read(key, limit),
    )
