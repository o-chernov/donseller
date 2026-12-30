"""Выполнение одного задания в синхронном воркере с короткими транзакциями БД."""

import asyncio
import uuid
from collections.abc import Callable
from dataclasses import dataclass

from app.core.database import worker_session
from app.core.file_storage import FileStorageError
from app.modules.catalog.domain.product_category import CategoryOption, list_category_options
from app.modules.photos.domain.photo import PhotoSize
from app.modules.photos.domain.photo_copy import PhotoCopy, find_photo_copies
from app.modules.product_by_photo.domain.availability import Route
from app.modules.product_by_photo.domain.errors import (
    InvalidMaterials,
    MaterialRisk,
    PhotoRisk,
    ProviderUnavailable,
    SpeechUnclear,
    SuggestionUnavailable,
)
from app.modules.product_by_photo.domain.job import (
    JobAttempt,
    JobResult,
    JobState,
    begin_step,
    claim_job,
    finish_job,
    finish_transcription,
)
from app.modules.product_by_photo.domain.job_recording import read_recording
from app.modules.product_by_photo.domain.material_use import check_dictation, decide_material_use
from app.modules.product_by_photo.domain.product_describer import (
    DescriptionRequest,
    ProductDescriber,
    ProductSuggestion,
    validate_suggestion,
)
from app.modules.product_by_photo.domain.settings import (
    MAX_JOB_PHOTOS,
    DescriptionSettings,
)
from app.modules.product_by_photo.domain.speech_transcriber import (
    SpeechTranscriber,
    SpokenDetails,
    VoiceRecording,
)
from app.modules.product_by_photo.domain.usage import PaidStep

# Средний WebP с длинной стороной до 640 px. Внешнему исполнителю не нужен URL.
MAX_PHOTO_BYTES = 2 * 1024 * 1024


@dataclass(frozen=True)
class JobMaterials:
    """Доступные только захватившей задание попытке материалы вне сессии БД.

    Копии идут в порядке продавца. Только голос — файлы не читаются.
    """

    attempt: JobAttempt
    settings: DescriptionSettings
    photos: tuple[PhotoCopy, ...]
    recording: VoiceRecording | None
    categories: tuple[CategoryOption, ...]


def suggest_product(describer: ProductDescriber, request: DescriptionRequest) -> ProductSuggestion:
    """Один вызов по подготовленным материалам вне транзакции. Проверить даже локальный ответ."""
    if not request.photos and not (request.details and request.details.text.strip()):
        raise InvalidMaterials()
    if len(request.photos) > MAX_JOB_PHOTOS or any(
        not photo or len(photo) > MAX_PHOTO_BYTES for photo in request.photos
    ):
        raise InvalidMaterials()
    check_dictation(request.details)
    return decide_material_use(describer.suggest(request), request)


async def claim_materials(job_id: uuid.UUID, *, voice_available: bool = False) -> JobMaterials | None:
    """В worker_session проверить точку и материалы, вызвать claim_job и commit.

    Вернуть None, если выполняет другая попытка, результат уже получен
    или действие погашено. Не отдавать ORM-объекты за пределы сессии.
    """
    async with worker_session() as session:
        claimed = await claim_job(session, job_id, voice_available=voice_available)
        materials = None
        if claimed is not None:
            attempt, settings, photo_ids = claimed
            materials = JobMaterials(
                attempt, settings,
                await find_photo_copies(session, photo_ids, PhotoSize.MEDIUM, MAX_PHOTO_BYTES),
                await read_recording(session, job_id) if attempt.reservation.with_voice else None,
                await list_category_options(session),
            )
        await session.commit()
        return materials


async def start_paid_step(attempt: JobAttempt, step: PaidStep) -> bool:
    """В отдельной транзакции выполнить begin_step и commit до вызова поставщика.

    При отказе пропустить сетевой вызов. Для следующего шага заново проверить
    выключатель, доступ, срок и владение попыткой без повторного резервирования.
    """
    async with worker_session() as session:
        allowed = await begin_step(session, attempt, step)
        await session.commit()
        return allowed


async def release_recording(
    attempt: JobAttempt, *, recognized: bool, failure: ProviderUnavailable | None = None,
) -> None:
    """Удалить закрытую запись после распознавания, в том числе при ошибке.

    В своей транзакции проверить попытку и зафиксировать удаление до описания.
    Отметить только успех или отказ этапа. Текст речи не записывать.
    Повтор удаления безопасен.
    """
    async with worker_session() as session:
        await finish_transcription(session, attempt, recognized=recognized, failure=failure)
        await session.commit()


async def complete_attempt(
    attempt: JobAttempt, result: JobResult, failure: ProviderUnavailable | None = None,
    *, review_indices: tuple[int, ...] = (),
) -> None:
    """Проверить поля по актуальному справочнику и завершить через finish_job.

    Зафиксировать итог в worker_session. Любая поздняя запись после истечения
    срока или смены попытки не должна влиять на уже закрытое задание.
    """
    async with worker_session() as session:
        if result.suggestion is not None:
            try:
                categories = await list_category_options(session)
                checked = validate_suggestion(result.suggestion, categories)
                result = JobResult(JobState.READY, checked, None)
            except SuggestionUnavailable:
                result = JobResult(JobState.FAILED, None, SuggestionUnavailable.code)
        await finish_job(session, attempt, result, failure=failure, review_indices=review_indices)
        await session.commit()


def _recognize(
    attempt: JobAttempt, recording: VoiceRecording, transcriber: SpeechTranscriber,
) -> SpokenDetails | None:
    """Запись снимается до описания. Отказ в начале этапа уже закрыл задание."""
    if not asyncio.run(start_paid_step(attempt, PaidStep.TRANSCRIPTION)):
        return None
    recognized = False
    failure = None
    try:
        details = transcriber.transcribe(recording)
        if not details.text.strip():
            raise SpeechUnclear()
        recognized = True
        return details
    except SpeechUnclear:
        raise SpeechUnclear() from None
    except Exception as error:  # noqa: BLE001 — ошибка клиента может содержать расшифровку.
        failure = error if isinstance(error, ProviderUnavailable) else ProviderUnavailable()
        raise failure from None
    finally:
        asyncio.run(release_recording(attempt, recognized=recognized, failure=failure))


def process_job(
    job_id: uuid.UUID,
    *,
    get_describer: Callable[[Route], ProductDescriber],
    get_transcriber: Callable[[Route], SpeechTranscriber] | None = None,
    read_file: Callable[[str, int], bytes],
) -> None:
    """Координировать единственное заполнение, используя переданных исполнителей.

    Короткие операции БД вызываются через asyncio.run. Чтение файла принимает
    серверный ключ и верхнюю границу байтов. Внешние вызовы идут после commit.
    Распознаватель создаётся только для записи. Без фото хранилище не читается.
    В complete_attempt передаются проверенные поля или безопасный код.

    Повтор доставки, падение и неясный исход платного вызова не дают права
    повторять его. Из задания не возвращать ни материалы, ни текст в Celery.
    """
    materials = asyncio.run(claim_materials(job_id, voice_available=get_transcriber is not None))
    if materials is None:
        return
    attempt = materials.attempt
    failure = None
    review_indices = ()
    try:
        photos = tuple(copy.read(read_file, MAX_PHOTO_BYTES) for copy in materials.photos)
        if any(not photo or len(photo) > MAX_PHOTO_BYTES for photo in photos):
            raise InvalidMaterials()
        if attempt.reservation.with_voice != (materials.recording is not None):
            raise InvalidMaterials()
        describer = get_describer(attempt.route)
        details = None
        if materials.recording is not None:
            if get_transcriber is None:
                raise ProviderUnavailable()
            details = _recognize(attempt, materials.recording, get_transcriber(attempt.route))
            if details is None:
                return
            # Здесь проверяем до резервирования расхода, в suggest_product — и для локальной пробы.
            check_dictation(details)
    except (FileStorageError, InvalidMaterials):
        result = JobResult(JobState.FAILED, None, InvalidMaterials.code)
    except (SpeechUnclear, MaterialRisk) as error:
        result = JobResult(JobState.FAILED, None, error.code)
    except ProviderUnavailable:
        result = JobResult(JobState.FAILED, None, ProviderUnavailable.code)
    else:
        request = DescriptionRequest(photos, details, materials.categories, materials.settings)
        if not asyncio.run(start_paid_step(attempt, PaidStep.DESCRIPTION)):
            return
        try:
            suggestion = suggest_product(describer, request)
            result = JobResult(JobState.READY, suggestion, None)
        except PhotoRisk as risk:
            review_indices = risk.indices
            result = JobResult(JobState.FAILED, None, risk.code, review_indices[0])
        except MaterialRisk as risk:
            result = JobResult(JobState.FAILED, None, risk.code)
        except SuggestionUnavailable:
            result = JobResult(JobState.FAILED, None, SuggestionUnavailable.code)
        except Exception as error:  # noqa: BLE001 — граница внешнего исполнителя.
            failure = error if isinstance(error, ProviderUnavailable) else ProviderUnavailable()
            # Не передавать ошибку внешнего клиента в логи Celery и не повторять вызов.
            result = JobResult(JobState.FAILED, None, ProviderUnavailable.code)
    asyncio.run(complete_attempt(attempt, result, failure, review_indices=review_indices))
