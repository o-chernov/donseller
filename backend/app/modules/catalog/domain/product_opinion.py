"""Одна попытка второго мнения для редакции товара и версии правил каталога."""

import hashlib
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import StrEnum

from sqlalchemy import UniqueConstraint, func, or_, select
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column
from uuid6 import uuid7

from app.core.ai_models import ModelKey
from app.core.database import Base
from app.core.local_time import DISPLAY_TIMEZONE, local_day_start_utc
from app.core.outbox import add_event
from app.modules.catalog.domain.errors import ModerationItemChanged
from app.modules.catalog.domain.events import CatalogEvent
from app.modules.catalog.domain.moderation_queue import products_awaiting_moderation
from app.modules.catalog.domain.opinion_settings import (
    OpinionLimitReached,
    OpinionSettings,
    OpinionUnavailable,
    ReviewModels,
    opinion_settings,
)
from app.modules.catalog.domain.product import Product, lock_product_for_moderation
from app.modules.catalog.domain.product_reviewer import RULES_VERSION, Recommendation
from app.modules.photos.domain.photo import check_ai_photos

LIFETIME = timedelta(minutes=5)


class OpinionState(StrEnum):
    PENDING = "pending"
    LOADING = "loading"
    RUNNING = "running"
    READY = "ready"
    FAILED = "failed"
    STALE = "stale"


class ProductOpinion(Base):
    """Технический расход переживает удаление товара. Текста и файлов здесь нет."""

    __tablename__ = "product_opinions"
    __table_args__ = (UniqueConstraint("product_id", "submitted_at", "rules_version"),)

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid7)
    product_id: Mapped[uuid.UUID]
    submitted_at: Mapped[datetime]
    photo_order: Mapped[bytes]
    rules_version: Mapped[int]
    settings_version: Mapped[int]
    model: Mapped[ModelKey]
    profile_version: Mapped[int]
    state: Mapped[OpinionState]
    expires_at: Mapped[datetime] = mapped_column(index=True)
    started_at: Mapped[datetime | None] = mapped_column(index=True)
    recommendation: Mapped[Recommendation | None]
    signals: Mapped[list[dict] | None] = mapped_column(JSONB)

    def state_at(self, now: datetime) -> OpinionState:
        if self.state in (OpinionState.PENDING, OpinionState.LOADING, OpinionState.RUNNING) and self.expires_at <= now:
            return OpinionState.FAILED
        return self.state


@dataclass(frozen=True)
class OpinionUsage:
    started: int
    reserved: int


async def opinion_usage(session: AsyncSession, now: datetime) -> OpinionUsage:
    """Резерв истекает без воркера. Начатый вызов учитывается и при потере ответа."""
    day = local_day_start_utc(now.astimezone(DISPLAY_TIMEZONE).date())
    started = ProductOpinion.started_at >= day
    reserved = (
        ProductOpinion.state.in_((OpinionState.PENDING, OpinionState.LOADING))
        & (ProductOpinion.expires_at > now)
    )
    row = (await session.execute(
        select(func.count().filter(started), func.count().filter(reserved)).where(or_(started, reserved))
    )).one()
    return OpinionUsage(*row)


def photo_order_tag(product: Product) -> bytes:
    """Перестановка не меняет moderation_requested_at. Номер сигнала привязан к порядку."""
    return hashlib.sha256(b"".join(link.photo_id.bytes for link in product.photo_links)).digest()


async def current_submission(
    session: AsyncSession, product_id: uuid.UUID | None, submitted_at: datetime, max_photos: int,
) -> Product:
    """Повторить условия очереди и заблокировать актуальную заявку и допустимые фото."""
    product, point = await lock_product_for_moderation(session, product_id)
    pending = products_awaiting_moderation().where(Product.id == product.id).exists()
    if product.moderation_requested_at != submitted_at or not await session.scalar(select(pending)):
        raise ModerationItemChanged()
    ids = [link.photo_id for link in product.photo_links]
    if not 1 <= len(ids) <= max_photos:
        raise OpinionUnavailable()
    if await check_ai_photos(session, point.seller_id, ids) != ():
        raise OpinionUnavailable()
    return product


async def request_opinion(
    session: AsyncSession, product_id: uuid.UUID | None, submitted_at: datetime, version: int, models: ReviewModels,
) -> None:
    """Тот же запрос из другой вкладки не создаёт вторую попытку и событие."""
    settings = await opinion_settings(session, lock=True)
    model = models.require(settings)
    if settings.version != version:
        raise OpinionUnavailable()
    product = await current_submission(session, product_id, submitted_at, model.max_photos)
    if await session.scalar(select(ProductOpinion.id).where(
        ProductOpinion.product_id == product.id, ProductOpinion.submitted_at == submitted_at,
        ProductOpinion.rules_version == RULES_VERSION,
    )):
        return
    now = datetime.now(UTC)
    usage = await opinion_usage(session, now)
    if usage.started + usage.reserved >= settings.daily_limit:
        reset = local_day_start_utc(now.astimezone(DISPLAY_TIMEZONE).date() + timedelta(days=1))
        raise OpinionLimitReached(retry_after_seconds=max(1, int((reset - now).total_seconds()) + 1))
    job = ProductOpinion(
        id=uuid7(), product_id=product.id, submitted_at=submitted_at, rules_version=RULES_VERSION,
        photo_order=photo_order_tag(product), model=model.key, profile_version=model.version,
        settings_version=settings.version, state=OpinionState.PENDING, expires_at=now + LIFETIME,
    )
    session.add(job)
    add_event(session, CatalogEvent.PRODUCT_OPINION_REQUESTED, {"opinion_id": str(job.id)})


async def verify_attempt(
    session: AsyncSession, job: ProductOpinion, settings: OpinionSettings, models: ReviewModels,
) -> Product:
    """Не менять модель в пути и не показывать устаревшие указатели на фото."""
    model = models.require(settings)
    if (job.settings_version != settings.version or job.rules_version != RULES_VERSION
            or job.model != model.key or job.profile_version != model.version):
        raise OpinionUnavailable()
    product = await current_submission(session, job.product_id, job.submitted_at, model.max_photos)
    if job.photo_order != photo_order_tag(product) or job.expires_at <= datetime.now(UTC):
        raise ModerationItemChanged()
    return product
