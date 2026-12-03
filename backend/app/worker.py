import asyncio
import tempfile
from pathlib import Path

from celery import Celery

from app.core.outbox import relay_outbox_events
from app.core.settings import settings
from app.modules.auth.domain.events import AuthEvent
from app.modules.auth.subscribers.send_email_confirmation import send_email_confirmation
from app.modules.auth.subscribers.send_password_change_code import send_password_change_code
from app.modules.auth.subscribers.send_password_changed_notice import (
    send_password_changed_notice,
)
from app.modules.auth.subscribers.send_password_reset_link import send_password_reset_link
from app.modules.catalog.domain.events import CatalogEvent
from app.modules.seller_app.subscribers.send_moderation_notice import send_moderation_notice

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
    # Удалённое управление (celery inspect, celery control) не используем.
    # Его очередь pidbox Celery создаёт временной и неэксклюзивной, а RabbitMQ 4
    # такие очереди запрещает: воркер не смог бы подписаться на брокер.
    # Знакомство и переговоры воркеров (mingle, gossip, heartbeat) выключены
    # флагами в команде worker: воркер у нас один
    worker_enable_remote_control=False,
)

# Подписчики событий outbox
EVENT_SUBSCRIBERS = {
    AuthEvent.USER_REGISTERED: [send_email_confirmation],
    AuthEvent.EMAIL_CONFIRMATION_REQUESTED: [send_email_confirmation],
    AuthEvent.PASSWORD_RESET_REQUESTED: [send_password_reset_link],
    AuthEvent.PASSWORD_CHANGE_REQUESTED: [send_password_change_code],
    AuthEvent.PASSWORD_CHANGED: [send_password_changed_notice],
    # Решения проверки — письмо продавцу
    CatalogEvent.TRADE_POINT_APPROVED: [send_moderation_notice],
    CatalogEvent.TRADE_POINT_REJECTED: [send_moderation_notice],
    CatalogEvent.PRODUCT_REJECTED: [send_moderation_notice],
}

# Отметка о живом воркере для healthcheck в compose: ретранслятор обновляет её
# после каждого успешного прохода. Лежит во временной папке — в контейнере
# это /tmp в памяти
WORKER_ALIVE_FILE = Path(tempfile.gettempdir()) / "donseller-worker-alive"


# Перенос событий из таблицы outbox_events в очередь подписчикам
@celery_app.task(name="outbox.relay")
def relay_outbox() -> None:
    asyncio.run(relay_outbox_events(EVENT_SUBSCRIBERS))
    WORKER_ALIVE_FILE.touch()


# Ретранслятор — каждые 5 секунд. Запуск живёт 30 секунд: expires — воркер
# выбросит устаревший запуск, expiration — RabbitMQ сам удалит его из очереди,
# даже если воркер лежит. Так запуски не копятся, пока воркер не работает
OUTBOX_RELAY_INTERVAL_SECONDS = 5
OUTBOX_RELAY_LIFETIME_SECONDS = 30
celery_app.conf.beat_schedule = {
    "relay-outbox": {
        "task": "outbox.relay",
        "schedule": OUTBOX_RELAY_INTERVAL_SECONDS,
        "options": {
            "expires": OUTBOX_RELAY_LIFETIME_SECONDS,
            "expiration": OUTBOX_RELAY_LIFETIME_SECONDS,
        },
    },
}
