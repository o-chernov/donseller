"""Запуск заполнения из формы нового товара. Один запрос для всех наборов материалов."""

import asyncio
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime

from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.catalog.domain.photo_set import PhotoLimits
from app.modules.product_by_photo.domain.access import (
    PhotoAssistanceAccess,
    ensure_job_owner,
    find_job_settings,
    job_access,
)
from app.modules.product_by_photo.domain.errors import AssistanceUnavailable, InvalidMaterials
from app.modules.product_by_photo.domain.inputs import input_photo_ids, prepare_recording
from app.modules.product_by_photo.domain.job import JobState, create_job
from app.modules.product_by_photo.domain.settings import MAX_JOB_PHOTOS, AvailableModels


@dataclass(frozen=True)
class SuggestionSubmission:
    """Данные одного действия. Отсутствующая запись отличается от пустого файла."""

    request_key: uuid.UUID
    settings_version: int
    photo_ids: tuple[str, ...]
    recording: bytes | None = field(repr=False)


@dataclass(frozen=True)
class AcceptedSuggestion:
    """Квитанция для опроса состояния, в том числе при повторной отправке."""

    job_id: uuid.UUID
    state: JobState
    access: PhotoAssistanceAccess


async def request_product_suggestion(
    session: AsyncSession,
    seller_id: uuid.UUID,
    trade_point_id: uuid.UUID | None,
    read_submission: Callable[[], Awaitable[SuggestionSubmission]],
    now: datetime | None = None,
    *, available: AvailableModels,
) -> AcceptedSuggestion:
    """Принять действие подтверждённого продавца в своей допущенной точке.

    Вход передаёт ограниченное чтение материалов. Не держать соединение
    при ожидании загрузки или нормализации звука. Перед резервом перечитать
    тариф, настройки и доступ к точке, проверить версию и validate_inputs.
    При изменении условий вернуть SettingsChanged с актуальными возможностями.

    Вызвать create_job и зафиксировать задание с событием до ответа. Для
    повтора с тем же ключом и материалами вернуть прежнее задание без нового
    расхода. Ошибки допуска и валидации не создают частичного задания.
    """
    if trade_point_id is None:
        raise AssistanceUnavailable()
    await ensure_job_owner(session, seller_id, trade_point_id)
    await session.commit()
    try:
        async with asyncio.timeout(10):
            submission = await read_submission()
    except TimeoutError:
        raise InvalidMaterials() from None
    recording = None
    if submission.recording is not None:
        if not available.voice_available:
            raise InvalidMaterials()
        recording = await asyncio.to_thread(prepare_recording, submission.recording)
    photo_ids = input_photo_ids(submission.photo_ids, PhotoLimits(0 if recording else 1, MAX_JOB_PHOTOS))

    # Время приёма определяем после чтения. За это время точку могли закрыть.
    await ensure_job_owner(session, seller_id, trade_point_id, for_insert=True)
    settings = await find_job_settings(session, voice_available=available.voice_available, for_action=True)
    accepted_at = now or datetime.now(UTC)
    job = await create_job(
        session, seller_id=seller_id, trade_point_id=trade_point_id,
        request_key=submission.request_key, photo_ids=photo_ids, recording=recording,
        settings_version=submission.settings_version, settings=settings, now=accepted_at, available=available,
    )
    await session.flush()
    access = await job_access(session, seller_id, settings, accepted_at)
    receipt = AcceptedSuggestion(job.id, job.state, access)
    await session.commit()
    return receipt
