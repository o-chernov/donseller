import asyncio
import tempfile
from datetime import UTC, datetime
from pathlib import Path

from celery import Celery
from celery.schedules import crontab

from app.core.database import worker_session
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
from app.modules.catalog.domain.photo_publication import PhotoPublication
from app.modules.catalog.domain.product_photo import ProductPhoto
from app.modules.catalog.domain.storefront_banner import StorefrontBanner
from app.modules.catalog.domain.trade_point import TradePoint
from app.modules.catalog.domain.trade_point_photo import TradePointPhoto
from app.modules.catalog.features.delete_expired_phone_actions.service import (
    delete_expired_phone_actions,
)
from app.modules.catalog.features.publish_photo.service import due_publications
from app.modules.catalog.subscribers.publish_requested_photo import publish_requested_photo
from app.modules.catalog.subscribers.review_requested_product import review_requested_product
from app.modules.photos.features.delete_unused_photos.service import delete_unused_photos
from app.modules.product_by_photo.domain.events import ProductByPhotoEvent
from app.modules.product_by_photo.domain.job_photo import JobPhoto
from app.modules.product_by_photo.features.expire_jobs.service import expire_jobs
from app.modules.product_by_photo.subscribers.process_requested_job import process_requested_job
from app.modules.seller_app.subscribers.send_campaign_cancelled_notice import (
    send_campaign_cancelled_notice,
)
from app.modules.seller_app.subscribers.send_moderation_notice import send_moderation_notice
from app.modules.seller_app.subscribers.send_place_awarded_notice import send_place_awarded_notice
from app.modules.seller_campaigns.domain.events import SellerCampaignEvent
from app.modules.seller_campaigns.features.award_places.service import award_places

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
    CatalogEvent.PHOTO_PUBLICATION_REQUESTED: [publish_requested_photo],
    ProductByPhotoEvent.JOB_REQUESTED: [process_requested_job],
    AuthEvent.USER_REGISTERED: [send_email_confirmation],
    AuthEvent.EMAIL_CONFIRMATION_REQUESTED: [send_email_confirmation],
    AuthEvent.PASSWORD_RESET_REQUESTED: [send_password_reset_link],
    AuthEvent.PASSWORD_CHANGE_REQUESTED: [send_password_change_code],
    AuthEvent.PASSWORD_CHANGED: [send_password_changed_notice],
    # Решения проверки — письмо продавцу
    CatalogEvent.TRADE_POINT_APPROVED: [send_moderation_notice],
    CatalogEvent.TRADE_POINT_REJECTED: [send_moderation_notice],
    CatalogEvent.PRODUCT_REJECTED: [send_moderation_notice],
    CatalogEvent.PRODUCT_OPINION_REQUESTED: [review_requested_product],
    # Акции для продавцов — письмо продавцу
    SellerCampaignEvent.PLACE_AWARDED: [send_place_awarded_notice],
    SellerCampaignEvent.CAMPAIGN_CANCELLED: [send_campaign_cancelled_notice],
}

# Где используются фото. Уборка стирает фото, на которое не ссылается ни одна
# из этих колонок: появится новая (фото в отзыве) — добавить её сюда.
# Список сверяет с базой tests/test_photo_cleanup.py
PHOTO_USAGES = (
    ProductPhoto.photo_id, TradePointPhoto.photo_id, TradePoint.avatar_photo_id,
    StorefrontBanner.photo_id, JobPhoto.photo_id, PhotoPublication.photo_id,
)

# Отметка о живом воркере для healthcheck в compose: ретранслятор обновляет её
# после каждого успешного прохода. Лежит во временной папке — в контейнере
# это /tmp в памяти
WORKER_ALIVE_FILE = Path(tempfile.gettempdir()) / "donseller-worker-alive"


# Перенос событий из таблицы outbox_events в очередь подписчикам
@celery_app.task(name="outbox.relay")
def relay_outbox() -> None:
    asyncio.run(relay_outbox_events(EVENT_SUBSCRIBERS))
    WORKER_ALIVE_FILE.touch()


@celery_app.task(name="catalog.reconcile_photos")
def reconcile_photos() -> None:
    """Запустить просроченные задания. Дубликаты отсекаются при захвате фото."""
    for photo_id in asyncio.run(due_publications(datetime.now(UTC))):
        publish_requested_photo.delay(photo_id=str(photo_id))


# Стереть фото, которые никому не нужны
@celery_app.task(name="photos.delete_unused")
def clean_up_photos() -> None:
    asyncio.run(delete_unused_photos(PHOTO_USAGES, datetime.now(UTC)))


async def _delete_expired_actions() -> None:
    async with worker_session() as session:
        await delete_expired_phone_actions(session, datetime.now(UTC))


@celery_app.task(name="catalog.delete_expired_phone_actions")
def clean_up_phone_actions() -> None:
    asyncio.run(_delete_expired_actions())


async def _expire_assistance_jobs() -> None:
    async with worker_session() as session:
        await expire_jobs(session, datetime.now(UTC))


@celery_app.task(name="product_by_photo.expire_jobs")
def clean_up_assistance_jobs() -> None:
    asyncio.run(_expire_assistance_jobs())


# Раздать места в идущих акциях для продавцов
@celery_app.task(name="seller_campaigns.award_places")
def award_campaign_places() -> None:
    asyncio.run(award_places(datetime.now(UTC)))


# Ретранслятор — каждые 5 секунд. Запуск живёт 30 секунд: expires — воркер
# выбросит устаревший запуск, expiration — RabbitMQ сам удалит его из очереди,
# даже если воркер лежит. Так запуски не копятся, пока воркер не работает
OUTBOX_RELAY_INTERVAL_SECONDS = 5
OUTBOX_RELAY_LIFETIME_SECONDS = 30
# Уборка фото — раз в час, в 17 минут. Время по часам, а не «через час
# после запуска»: после каждого выпуска расписание начинается заново
PHOTO_CLEANUP_MINUTE = 17
PHOTO_CLEANUP_LIFETIME_SECONDS = 10 * 60
# Раздача мест в акциях — раз в минуту: продавец ждёт места не дольше
# минуты, а без новых мест проход — пара лёгких запросов. Запуск живёт
# минуту: следующий всё равно придёт
CAMPAIGN_PLACES_LIFETIME_SECONDS = 60
celery_app.conf.beat_schedule = {
    "reconcile-photos": {
        "task": "catalog.reconcile_photos",
        "schedule": crontab(),
        "options": {"expires": 60, "expiration": 60},
    },
    "expire-product-assistance-jobs": {
        "task": "product_by_photo.expire_jobs",
        "schedule": crontab(),
        "options": {"expires": 60, "expiration": 60},
    },
    "relay-outbox": {
        "task": "outbox.relay",
        "schedule": OUTBOX_RELAY_INTERVAL_SECONDS,
        "options": {
            "expires": OUTBOX_RELAY_LIFETIME_SECONDS,
            "expiration": OUTBOX_RELAY_LIFETIME_SECONDS,
        },
    },
    "delete-expired-phone-actions": {
        "task": "catalog.delete_expired_phone_actions",
        "schedule": crontab(minute=37),
        "options": {"expires": 600, "expiration": 600},
    },
    "delete-unused-photos": {
        "task": "photos.delete_unused",
        "schedule": crontab(minute=PHOTO_CLEANUP_MINUTE),
        "options": {
            "expires": PHOTO_CLEANUP_LIFETIME_SECONDS,
            "expiration": PHOTO_CLEANUP_LIFETIME_SECONDS,
        },
    },
    "award-campaign-places": {
        "task": "seller_campaigns.award_places",
        "schedule": crontab(),
        "options": {
            "expires": CAMPAIGN_PLACES_LIFETIME_SECONDS,
            "expiration": CAMPAIGN_PLACES_LIFETIME_SECONDS,
        },
    },
}
