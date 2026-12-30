"""Временное задание, повтор одного действия и операции под блокировками БД."""

import hashlib
import math
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import StrEnum

from sqlalchemy import ForeignKey, String, UniqueConstraint, delete, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column
from uuid6 import uuid7

from app.core.database import Base
from app.core.errors import AppError
from app.core.outbox import add_event
from app.modules.photos.domain.photo import check_ai_photos, request_photo_review
from app.modules.product_by_photo.domain.access import ensure_job_owner, find_job_settings, job_access
from app.modules.product_by_photo.domain.availability import Route, report_step, reserve_route, route_still_open
from app.modules.product_by_photo.domain.errors import (
    AssistanceUnavailable,
    DailyLimitReached,
    InvalidMaterials,
    JobUnavailable,
    PhotoRisk,
    ProviderUnavailable,
    RequestKeyConflict,
    SettingsChanged,
)
from app.modules.product_by_photo.domain.events import ProductByPhotoEvent
from app.modules.product_by_photo.domain.inputs import validate_inputs, validate_selection
from app.modules.product_by_photo.domain.job_photo import JobPhoto
from app.modules.product_by_photo.domain.job_recording import JobRecording, delete_recording, store_recording
from app.modules.product_by_photo.domain.product_describer import ProductSuggestion
from app.modules.product_by_photo.domain.settings import (
    MAX_INSTRUCTION_LENGTH,
    AssistanceSettings,
    AvailableModels,
    DescriptionModelKey,
    DescriptionSettings,
    DescriptionStyle,
    Provider,
    QualityProfile,
    SpeechRoute,
    find_settings,
)
from app.modules.product_by_photo.domain.speech_transcriber import VoiceRecording
from app.modules.product_by_photo.domain.usage import (
    LockedUsage,
    PaidStep,
    UsageReservation,
    lock_usage,
    period_start,
    reserve_usage,
    settle_usage,
)

ACTION_LIFETIME = timedelta(minutes=30)
RESULT_LIFETIME = timedelta(minutes=30)
JOB_LIFETIME = timedelta(minutes=5)
ATTEMPT_LIFETIME = timedelta(minutes=2)


class JobState(StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    READY = "ready"
    FAILED = "failed"
    EXPIRED = "expired"


@dataclass(frozen=True)
class JobAttempt:
    """Право конкретного запуска завершать задание до истечения срока захвата."""

    attempt_id: uuid.UUID
    reservation: UsageReservation
    lease_until: datetime
    route: Route


@dataclass(frozen=True)
class JobResult:
    """При отказе только безопасный код и номер в выбранном наборе, если он известен."""

    state: JobState
    suggestion: ProductSuggestion | None
    error_code: str | None
    photo_index: int | None = None


class SuggestionJob(Base):
    """Снимок условий и результат. Поле expires_at задаёт ближайшую границу состояния.

    При удалении точки работа всё ещё должна освободить резерв проекта.
    Временные связи с фото живут отдельно и удаляются сразу после завершения.
    """

    __tablename__ = "product_assistance_jobs"
    __table_args__ = (UniqueConstraint("seller_id", "request_key"),)

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    seller_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"))
    trade_point_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("trade_points.id", ondelete="SET NULL"), index=True
    )
    request_key: Mapped[uuid.UUID]
    input_fingerprint: Mapped[bytes]
    state: Mapped[JobState]
    created_at: Mapped[datetime]
    expires_at: Mapped[datetime] = mapped_column(index=True)
    attempt_id: Mapped[uuid.UUID | None]
    # Старые задания без признаков речи выполняются по фото. Новым записям
    # начальное состояние задаёт приложение, в том числе при INSERT ... RETURNING.
    with_voice: Mapped[bool | None] = mapped_column(default=False)
    transcription_started: Mapped[bool | None] = mapped_column(default=False)
    transcription_completed: Mapped[bool | None] = mapped_column(default=False)
    description_started: Mapped[bool]
    settings_version: Mapped[int]
    model: Mapped[DescriptionModelKey]
    provider: Mapped[Provider | None]
    speech_route: Mapped[SpeechRoute | None]
    profile_version: Mapped[int | None]
    quality: Mapped[QualityProfile]
    style: Mapped[DescriptionStyle]
    target_length: Mapped[int]
    additional_instruction: Mapped[str] = mapped_column(String(MAX_INSTRUCTION_LENGTH))
    name: Mapped[str | None]
    category_id: Mapped[uuid.UUID | None]
    description: Mapped[str | None]
    error_code: Mapped[str | None]
    photo_index: Mapped[int | None]

    def description_settings(self) -> DescriptionSettings:
        return DescriptionSettings(
            self.model, self.quality, self.style, self.target_length, self.additional_instruction
        )

    def result(self) -> JobResult:
        suggestion = None
        if self.state == JobState.READY:
            suggestion = ProductSuggestion(self.name, self.category_id, self.description)
        return JobResult(self.state, suggestion, self.error_code, self.photo_index)

    def is_current(self, attempt: JobAttempt) -> bool:
        return self.state == JobState.RUNNING and self.attempt_id == attempt.attempt_id


async def find_job_result(
    session: AsyncSession, seller_id: uuid.UUID, point_id: uuid.UUID, job_id: uuid.UUID, now: datetime
) -> JobResult:
    """Чтение не продлевает срок и не извлекает вложения задания."""
    job = await session.scalar(
        select(SuggestionJob).where(
            SuggestionJob.id == job_id, SuggestionJob.seller_id == seller_id,
            SuggestionJob.trade_point_id == point_id, SuggestionJob.expires_at > now,
            SuggestionJob.state != JobState.EXPIRED,
        )
    )
    if job is None:
        raise JobUnavailable()
    return job.result()


def _repeat(job: SuggestionJob, fingerprint: bytes, now: datetime) -> SuggestionJob:
    if job.input_fingerprint != fingerprint:
        raise RequestKeyConflict()
    if job.expires_at <= now or job.state == JobState.EXPIRED:
        raise JobUnavailable()
    return job


async def _require_photos(session: AsyncSession, seller_id: uuid.UUID, photo_ids: tuple[uuid.UUID, ...]) -> None:
    indices = await check_ai_photos(session, seller_id, photo_ids)
    if indices is None:
        raise InvalidMaterials()
    if indices:
        raise PhotoRisk(indices)


async def create_job(
    session: AsyncSession, *, seller_id: uuid.UUID, trade_point_id: uuid.UUID,
    request_key: uuid.UUID, photo_ids: tuple[uuid.UUID, ...], settings_version: int,
    settings: AssistanceSettings, now: datetime, available: AvailableModels,
    recording: VoiceRecording | None = None,
) -> SuggestionJob:
    """Повтор не требует свободной квоты и не изменяет исходные настройки задания.

    Внутри одних суток запросы сериализуются строкой проекта. На границе суток
    последнюю гонку закрывает UNIQUE и ON CONFLICT без повторного резерва.
    """
    with_voice = recording is not None
    digest = hashlib.sha256(trade_point_id.bytes + b"".join(photo_id.bytes for photo_id in photo_ids))
    if recording is not None:
        digest.update(b"voice")
        digest.update(recording.content)
    fingerprint = digest.digest()
    by_key = select(SuggestionJob).where(
        SuggestionJob.seller_id == seller_id, SuggestionJob.request_key == request_key
    )
    previous = await session.scalar(by_key)
    if previous is not None:
        return _repeat(previous, fingerprint, now)

    usage = await lock_usage(session, seller_id, period_start(now), create=True)
    previous = await session.scalar(by_key)
    if previous is not None:
        return _repeat(previous, fingerprint, now)

    access = await job_access(session, seller_id, settings, now)
    if settings_version != settings.version:
        raise SettingsChanged(access=access)
    inputs = validate_inputs(access, tuple(map(str, photo_ids)), recording)
    await _require_photos(session, seller_id, inputs.photo_ids)
    if not (access.remaining_voice_fills if with_voice else access.remaining_fills):
        retry = max(1, math.ceil((access.resets_at - now).total_seconds()))
        raise DailyLimitReached(retry_after_seconds=retry, access=access)

    description = settings.description
    job_id = uuid7()
    route = await reserve_route(
        session, settings, available, now, job_id, now + JOB_LIFETIME,
        with_voice=with_voice, photos=len(inputs.photo_ids),
    )
    job = await session.scalar(
        insert(SuggestionJob)
        .values(
            id=job_id, seller_id=seller_id, trade_point_id=trade_point_id,
            request_key=request_key, input_fingerprint=fingerprint,
            state=JobState.PENDING, created_at=now, expires_at=now + JOB_LIFETIME,
            with_voice=with_voice,
            settings_version=settings.version, description_started=False,
            model=route.model, provider=route.provider, profile_version=route.version,
            speech_route=route.speech, quality=description.quality, style=description.style,
            target_length=description.target_length,
            additional_instruction=description.additional_instruction,
        )
        .on_conflict_do_nothing(index_elements=["seller_id", "request_key"])
        .returning(SuggestionJob)
    )
    if job is None:
        return _repeat((await session.scalars(by_key)).one(), fingerprint, now)
    reserve_usage(usage, with_voice=with_voice)
    if recording is not None:
        store_recording(session, JobRecording(job.id, recording))
    session.add_all(
        JobPhoto(job_id=job.id, photo_id=photo_id, position=position)
        for position, photo_id in enumerate(inputs.photo_ids)
    )
    add_event(session, ProductByPhotoEvent.JOB_REQUESTED, {"job_id": str(job.id)})
    return job


async def _locked_job(
    session: AsyncSession, job_id: uuid.UUID
) -> tuple[SuggestionJob, LockedUsage] | None:
    """Прочитать неизменяемые координаты счётчиков, затем заново загрузить под блокировкой."""
    row = (await session.execute(
        select(SuggestionJob.seller_id, SuggestionJob.created_at).where(SuggestionJob.id == job_id)
    )).one_or_none()
    if row is None:
        return None
    usage = await lock_usage(session, row.seller_id, period_start(row.created_at))
    job = await session.get(
        SuggestionJob, job_id, with_for_update={"key_share": True}, populate_existing=True
    )
    return (job, usage) if job is not None else None


async def _close(
    session: AsyncSession, job: SuggestionJob, usage: LockedUsage, result: JobResult, now: datetime
) -> None:
    """Единственный переход, закрывающий резерв. Вызывать только под блокировкой."""
    if job.state not in (JobState.PENDING, JobState.RUNNING):
        return
    if job.expires_at <= now:
        result = JobResult(JobState.EXPIRED, None, None)
    job.state = result.state
    job.error_code = result.error_code
    job.photo_index = result.photo_index
    if result.state == JobState.READY and result.suggestion:
        job.name = result.suggestion.name
        job.category_id = result.suggestion.category_id
        job.description = result.suggestion.description
    job.expires_at = (
        job.created_at + ACTION_LIFETIME if result.state == JobState.EXPIRED
        else now + RESULT_LIFETIME
    )
    await session.execute(delete(JobPhoto).where(JobPhoto.job_id == job.id))
    if job.with_voice:
        await delete_recording(session, job.id)
    settle_usage(
        usage, useful_result=result.state == JobState.READY,
        with_voice=bool(job.with_voice), transcription_started=bool(job.transcription_started),
        description_started=job.description_started,
    )


async def _check_action(
    session: AsyncSession, job: SuggestionJob, usage: LockedUsage,
    settings: AssistanceSettings, now: datetime,
) -> tuple[uuid.UUID, ...] | None:
    """Повторно проверить права, сохраняя собственный уже выданный резерв.

    Снижение остатка до нуля из-за этого же задания не должно отменять его.
    Указание и стиль остаются из принятой редакции.
    """
    if job.expires_at <= now:
        await _close(session, job, usage, JobResult(JobState.EXPIRED, None, None), now)
        return None
    try:
        await ensure_job_owner(session, job.seller_id, job.trade_point_id)
        access = await job_access(session, job.seller_id, settings, now)
        ids = tuple(await session.scalars(
            select(JobPhoto.photo_id).where(JobPhoto.job_id == job.id).order_by(JobPhoto.position)
        ))
        validate_selection(access, tuple(map(str, ids)), with_voice=bool(job.with_voice))
        await _require_photos(session, job.seller_id, ids)
    except PhotoRisk as risk:
        result = JobResult(JobState.FAILED, None, risk.code, risk.indices[0])
        await _close(session, job, usage, result, now)
        return None
    except AppError as error:
        code = InvalidMaterials.code if isinstance(error, InvalidMaterials) else AssistanceUnavailable.code
        await _close(session, job, usage, JobResult(JobState.FAILED, None, code), now)
        return None
    if not usage.has_reservation(with_voice=bool(job.with_voice)):
        raise RuntimeError("Нет резерва для описания")
    return ids


async def claim_job(
    session: AsyncSession, job_id: uuid.UUID, now: datetime | None = None, *, voice_available: bool = False,
) -> tuple[JobAttempt, DescriptionSettings, tuple[uuid.UUID, ...]] | None:
    """Только первая доставка ожидающего задания получает материалы и право на запуск."""
    settings = await find_job_settings(session, voice_available=voice_available, for_action=True)
    locked = await _locked_job(session, job_id)
    if locked is None:
        return None
    job, usage = locked
    if job.state != JobState.PENDING:
        return None
    # Ожидание блокировок тоже расходует срок задания.
    now = now or datetime.now(UTC)
    ids = await _check_action(session, job, usage, settings, now)
    if ids is None:
        return None
    if (
        not job.provider or not job.profile_version or not job.speech_route
        or bool(job.with_voice) != (job.speech_route != SpeechRoute.NONE)
    ):
        await _close(session, job, usage, JobResult(JobState.FAILED, None, ProviderUnavailable.code), now)
        return None
    route = Route(job.provider, job.model, job.speech_route, job.profile_version)
    job.state = JobState.RUNNING
    job.attempt_id = uuid7()
    job.expires_at = min(job.expires_at, now + ATTEMPT_LIFETIME)
    reservation = UsageReservation(job.id, job.seller_id, usage.project.period_start, bool(job.with_voice))
    attempt = JobAttempt(job.attempt_id, reservation, job.expires_at, route)
    return attempt, job.description_settings(), ids


async def begin_step(
    session: AsyncSession, attempt: JobAttempt, step: PaidStep, now: datetime | None = None
) -> bool:
    """Отметка в БД до сети исключает вторую отправку при неопределённом исходе."""
    settings = await find_job_settings(session, voice_available=attempt.reservation.with_voice, for_action=True)
    locked = await _locked_job(session, attempt.reservation.job_id)
    if locked is None:
        return False
    job, usage = locked
    if not job.is_current(attempt) or job.description_started:
        return False
    if step == PaidStep.TRANSCRIPTION:
        if not job.with_voice or job.transcription_started:
            return False
    elif step != PaidStep.DESCRIPTION or (job.with_voice and not job.transcription_completed):
        return False
    if await _check_action(session, job, usage, settings, now or datetime.now(UTC)) is None:
        return False
    if not await route_still_open(session, attempt.route, job.id, now or datetime.now(UTC)):
        result = JobResult(JobState.FAILED, None, ProviderUnavailable.code)
        await _close(session, job, usage, result, now or datetime.now(UTC))
        return False
    checked_at = now or datetime.now(UTC)
    if job.expires_at <= checked_at:
        await _close(session, job, usage, JobResult(JobState.EXPIRED, None, None), checked_at)
        return False
    if step == PaidStep.TRANSCRIPTION:
        job.transcription_started = True
    else:
        job.description_started = True
    return True


async def finish_transcription(
    session: AsyncSession, attempt: JobAttempt, *, recognized: bool,
    failure: ProviderUnavailable | None = None,
) -> None:
    """Снять запись до следующего этапа. Слова продавца остаются в памяти воркера."""
    locked = await _locked_job(session, attempt.reservation.job_id)
    if locked is None:
        return
    job, _ = locked
    if job.is_current(attempt) and job.transcription_started and not job.transcription_completed:
        await delete_recording(session, job.id)
        job.transcription_completed = recognized
        now = datetime.now(UTC)
        if now < job.expires_at:
            await report_step(
                session, attempt.route, job.id, now, (await find_settings(session)).failures,
                speech=True, failure=failure,
            )


async def finish_job(
    session: AsyncSession, attempt: JobAttempt, result: JobResult, now: datetime | None = None,
    *, failure: ProviderUnavailable | None = None, review_indices: tuple[int, ...] = (),
) -> None:
    """Не давать опоздавшему или повторному ответу менять расход и итог."""
    locked = await _locked_job(session, attempt.reservation.job_id)
    if locked is None:
        return
    job, usage = locked
    if not job.is_current(attempt):
        return
    if result.state == JobState.READY and (not job.description_started or not result.suggestion):
        raise ValueError("Нет начатого описания или результата")
    if result.state not in (JobState.READY, JobState.FAILED):
        raise ValueError("Неверное состояние завершения")
    # При удалении точки FK уже обнулён в заблокированной строке. Описание
    # могло быть оплачено, но получить эту подсказку больше некому.
    if job.trade_point_id is None and result.state == JobState.READY:
        result = JobResult(JobState.FAILED, None, AssistanceUnavailable.code)
    now = now or datetime.now(UTC)
    if job.description_started and now < job.expires_at:
        if result.state == JobState.FAILED and result.error_code == PhotoRisk.code and review_indices:
            # До удаления связей переводим номера выбранного набора в постоянные id.
            photo_ids = await session.scalars(select(JobPhoto.photo_id).where(
                JobPhoto.job_id == job.id, JobPhoto.position.in_([index - 1 for index in review_indices]),
            ))
            await request_photo_review(session, job.seller_id, photo_ids.all(), now)
        await report_step(
            session, attempt.route, job.id, now, (await find_settings(session)).failures,
            speech=False, failure=failure,
        )
    await _close(session, job, usage, result, now)


async def expire_job(session: AsyncSession, job_id: uuid.UUID, now: datetime) -> bool:
    """Погасить зависшее задание. Хранить ключ до конца окна даже без материалов."""
    locked = await _locked_job(session, job_id)
    if locked is None:
        return False
    job, usage = locked
    if job.expires_at > now:
        return False
    await _close(session, job, usage, JobResult(JobState.EXPIRED, None, None), now)
    if job.expires_at <= now:
        await session.delete(job)
    return True
