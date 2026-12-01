import asyncio

from celery import Celery

from app.core.outbox import relay_outbox_events
from app.core.settings import settings
from app.modules.auth.domain.events import AuthEvent
from app.modules.auth.subscribers.send_email_confirmation import send_email_confirmation
from app.modules.auth.subscribers.send_password_changed_notice import (
    send_password_changed_notice,
)
from app.modules.auth.subscribers.send_password_reset_link import send_password_reset_link

# Точка сборки фоновых задач: Celery, кто на какое событие реагирует,
# расписание. Запуск (deploy/compose.yaml):
#   celery -A app.worker:celery_app worker — выполняет задачи
#   celery -A app.worker:celery_app beat   — запускает задачи по расписанию
celery_app = Celery("donseller", broker=settings.RABBITMQ_URL)
celery_app.conf.update(
    # Расписание — в UTC
    timezone="UTC",
    enable_utc=True,
    # Результаты задач не нужны: письма либо ушли, либо задача повторится
    task_ignore_result=True,
    # Задача подтверждается после выполнения: упал воркер — задача не потеряна
    task_acks_late=True,
    worker_prefetch_multiplier=1,
    # RabbitMQ может подняться позже воркера: ждём его, а не падаем
    broker_connection_retry_on_startup=True,
)

# Подписчики событий outbox
EVENT_SUBSCRIBERS = {
    AuthEvent.USER_REGISTERED: [send_email_confirmation],
    AuthEvent.EMAIL_CONFIRMATION_REQUESTED: [send_email_confirmation],
    AuthEvent.PASSWORD_RESET_REQUESTED: [send_password_reset_link],
    AuthEvent.PASSWORD_CHANGED: [send_password_changed_notice],
}


# Перенос событий из таблицы outbox_events в очередь подписчикам
@celery_app.task(name="outbox.relay")
def relay_outbox() -> None:
    asyncio.run(relay_outbox_events(EVENT_SUBSCRIBERS))


# Ретранслятор — каждые 5 секунд. Если воркер лежал, накопившиеся запуски
# не выполняются пачкой: каждый живёт 5 секунд (expires)
OUTBOX_RELAY_INTERVAL_SECONDS = 5
celery_app.conf.beat_schedule = {
    "relay-outbox": {
        "task": "outbox.relay",
        "schedule": OUTBOX_RELAY_INTERVAL_SECONDS,
        "options": {"expires": OUTBOX_RELAY_INTERVAL_SECONDS},
    },
}
