"""Факты, на которые реагирует воркер помощника."""

from enum import StrEnum


class ProductByPhotoEvent(StrEnum):
    """Публикация через outbox в транзакции задания. В сообщении только job_id."""

    JOB_REQUESTED = "product_by_photo.job_requested"
