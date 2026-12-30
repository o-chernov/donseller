import time
from pathlib import Path

import pytest

from app import worker
from app.modules.product_by_photo.domain.events import ProductByPhotoEvent

# Настройки воркера под RabbitMQ 4 и отметка для healthcheck


def test_remote_control_is_disabled() -> None:
    # Очередь удалённого управления (pidbox) была бы временной и неэксклюзивной —
    # RabbitMQ 4 такие запрещает
    assert worker.celery_app.conf.worker_enable_remote_control is False


def test_relay_runs_expire_in_broker() -> None:
    options = worker.celery_app.conf.beat_schedule["relay-outbox"]["options"]

    # expiration — срок жизни сообщения в самом RabbitMQ: запуски не копятся,
    # пока воркер лежит
    assert options["expiration"] == 30
    assert options["expires"] == 30


def test_assistance_handler_and_minutely_cleanup_are_registered() -> None:
    handler, = worker.EVENT_SUBSCRIBERS[ProductByPhotoEvent.JOB_REQUESTED]
    assert worker.celery_app.tasks[handler.name] == handler
    cleanup = worker.celery_app.conf.beat_schedule["expire-product-assistance-jobs"]
    assert worker.celery_app.tasks[cleanup["task"]] == worker.clean_up_assistance_jobs
    assert cleanup["schedule"].minute == set(range(60))
    assert cleanup["options"] == {"expires": 60, "expiration": 60}
    assert worker.celery_app.conf.task_ignore_result


def test_relay_marks_worker_alive(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    alive_file = tmp_path / "donseller-worker-alive"
    monkeypatch.setattr(worker, "WORKER_ALIVE_FILE", alive_file)

    started = time.time()
    worker.relay_outbox()

    assert alive_file.exists()
    assert alive_file.stat().st_mtime >= started - 1
