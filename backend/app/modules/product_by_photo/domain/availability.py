"""Общее состояние сайта и воркера. Содержимого запросов и ответов здесь нет."""

import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import DateTime, select
from sqlalchemy.dialects.postgresql import ARRAY, insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base
from app.modules.product_by_photo.domain.errors import AssistanceUnavailable, FailureKind, ProviderUnavailable
from app.modules.product_by_photo.domain.settings import (
    MAX_FAILURES,
    AssistanceSettings,
    AvailableModels,
    DescriptionModelKey,
    FailurePolicy,
    ModelOption,
    Provider,
    SpeechRoute,
)


class Health(Base):
    """Пауза общей связи, одной модели или распознавания. Проба принадлежит одному заданию."""

    __tablename__ = "product_assistance_health"

    scope: Mapped[str] = mapped_column(primary_key=True)
    failures: Mapped[list[datetime]] = mapped_column(ARRAY(DateTime(timezone=True)))
    reason: Mapped[FailureKind | None]
    retry_at: Mapped[datetime | None]
    probe_job_id: Mapped[uuid.UUID | None]
    probe_until: Mapped[datetime | None]

    def accepts(self, now: datetime, job_id: uuid.UUID | None = None) -> bool:
        if self.reason == FailureKind.CONFIGURATION:
            return False
        if self.retry_at is None:
            return True
        if job_id is not None:
            return self.probe_job_id == job_id and self.probe_until is not None and self.probe_until > now
        return now >= self.retry_at and (self.probe_until is None or now >= self.probe_until)

    def report(
        self, job_id: uuid.UUID, now: datetime, policy: FailurePolicy, failure: ProviderUnavailable | None,
    ) -> None:
        """Поздний результат обычного задания не снимает паузу или чужую пробу."""
        probing = self.probe_job_id == job_id
        if not self.accepts(now, job_id):
            return
        self.probe_job_id = self.probe_until = None
        if failure is None:
            self.failures = []
            self.retry_at = self.reason = None
            return
        self.reason = failure.kind
        self.failures = [*self.failures, now][-MAX_FAILURES:]
        cutoff = now - timedelta(seconds=policy.failure_window_seconds)
        count = sum(stamp >= cutoff for stamp in self.failures)
        immediate = failure.kind in (FailureKind.QUOTA, FailureKind.CONFIGURATION, FailureKind.OUTAGE)
        if probing or immediate or failure.delay or count >= policy.failure_threshold:
            self.retry_at = now + timedelta(seconds=max(policy.pause_seconds, failure.delay))
            self.failures = []


@dataclass(frozen=True)
class Route:
    """Выбранный один раз получатель. Резерв не подменяет адресата у воркера."""

    provider: Provider
    model: DescriptionModelKey
    speech: SpeechRoute
    version: int

    @property
    def scopes(self) -> tuple[str, ...]:
        scopes = (f"provider:{self.provider}", f"model:{self.model}")
        return scopes if self.speech == SpeechRoute.NONE else (*scopes, f"speech:{self.speech}")

    def compatible(self, model: ModelOption) -> bool:
        return (
            model.key == self.model and model.provider == self.provider and model.version == self.version
            and self.speech in (SpeechRoute.NONE, model.speech)
        )


async def read_health(session: AsyncSession, *, lock: tuple[str, ...] = ()) -> dict[str, Health]:
    """При записи создавать недостающие строки и всегда брать блокировки в одном порядке."""
    query = select(Health).order_by(Health.scope).execution_options(populate_existing=True)
    if lock:
        await session.execute(
            insert(Health).values([{"scope": scope, "failures": []} for scope in sorted(lock)])
            .on_conflict_do_nothing()
        )
        query = query.where(Health.scope.in_(lock)).with_for_update()
    return {item.scope: item for item in await session.scalars(query)}


def select_route(
    settings: AssistanceSettings, available: AvailableModels, health: dict[str, Health],
    now: datetime, *, with_voice: bool, photos: int,
) -> Route | None:
    """Одинаковое правило формы и приёма. Резерв допустим только при паузе основной модели."""
    primary = available.option(settings.description.model)
    if not settings.enabled or not primary or primary.provider != settings.provider:
        return None
    if primary.key not in available.ready or photos > primary.max_photos:
        return None
    speech = primary.speech if with_voice else SpeechRoute.NONE
    if with_voice and (not available.voice_available or speech == SpeechRoute.NONE):
        return None
    for model in (primary, available.option(settings.fallback_model)):
        if not model or model.key not in available.ready or model.provider != primary.provider:
            continue
        if photos > model.max_photos or settings.description.quality not in model.profiles:
            continue
        if with_voice and (model.speech != speech or not model.accepts_text_only):
            continue
        route = Route(model.provider, model.key, speech, model.version)
        if all(scope not in health or health[scope].accepts(now) for scope in route.scopes):
            return route
    return None


async def allow_reconfigured_provider(session: AsyncSession, provider: Provider, now: datetime) -> None:
    """Администратор повторно включил помощника. Для исправленного ключа возможна одна проба."""
    state = await session.get(Health, f"provider:{provider}", with_for_update=True)
    if state is not None and state.reason == FailureKind.CONFIGURATION:
        state.reason = FailureKind.CONNECTION
        state.retry_at = now


async def reserve_route(
    session: AsyncSession, settings: AssistanceSettings, available: AvailableModels,
    now: datetime, job_id: uuid.UUID, expires_at: datetime, *, with_voice: bool, photos: int,
) -> Route:
    """Единственная проба после паузы закрепляется той же транзакцией, что и outbox."""
    model = available.option(settings.description.model)
    if not model:
        raise AssistanceUnavailable()
    scopes = Route(model.provider, model.key, model.speech if with_voice else SpeechRoute.NONE, model.version).scopes
    if settings.fallback_model:
        scopes = (*scopes, f"model:{settings.fallback_model}")
    health = await read_health(session, lock=scopes)
    route = select_route(settings, available, health, now, with_voice=with_voice, photos=photos)
    if not route:
        raise AssistanceUnavailable()
    for scope in route.scopes:
        state = health[scope]
        if state.retry_at is not None:
            state.probe_job_id = job_id
            state.probe_until = expires_at
    return route


async def route_still_open(session: AsyncSession, route: Route, job_id: uuid.UUID, now: datetime) -> bool:
    """Уже принятое задание не может само стать пробой или сменить модель."""
    health = await read_health(session, lock=route.scopes)
    return all(state.accepts(now, job_id) for state in health.values())


async def report_step(
    session: AsyncSession, route: Route, job_id: uuid.UUID, now: datetime, policy: FailurePolicy,
    *, speech: bool, failure: ProviderUnavailable | None,
) -> None:
    """Учесть только начатый этап. Отказ по содержанию не является техническим сбоем."""
    connection, model, *recognition = route.scopes
    stage = recognition[0] if speech else model
    states = await read_health(session, lock=(connection, stage))
    if failure and failure.kind != FailureKind.TECHNICAL:
        states[connection].report(job_id, now, policy, failure)
        return
    states[connection].report(job_id, now, policy, None)
    states[stage].report(job_id, now, policy, failure)
