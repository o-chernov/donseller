"""Набор материалов помощника проверяется отдельно от обязательных фото товара."""

import struct
import uuid
from dataclasses import dataclass

from app.modules.catalog.domain.photo_set import PhotoLimits, parse_photo_ids
from app.modules.product_by_photo.domain.access import PhotoAssistanceAccess
from app.modules.product_by_photo.domain.errors import AssistanceUnavailable, InvalidMaterials, SpeechUnclear
from app.modules.product_by_photo.domain.settings import MAX_RECORDING_SECONDS
from app.modules.product_by_photo.domain.speech_transcriber import VoiceRecording

SAMPLE_RATE = 16000
FRAME_BYTES = 2
MAX_PCM_BYTES = MAX_RECORDING_SECONDS * SAMPLE_RATE * FRAME_BYTES
MAX_RECORDING_BYTES = 44 + MAX_PCM_BYTES
PCM_FORMAT = struct.pack("<HHIIHH", 1, 1, SAMPLE_RATE, SAMPLE_RATE * FRAME_BYTES, FRAME_BYTES, 16)


@dataclass(frozen=True)
class SuggestionInputs:
    """Упорядоченные уникальные снимки и необязательная проверенная запись."""

    photo_ids: tuple[uuid.UUID, ...]
    recording: VoiceRecording | None


def prepare_recording(content: bytes) -> VoiceRecording:
    """Проверить фактические размеры, длительность и формат с ограничением ресурсов.

    Соблюсти MAX_RECORDING_SECONDS из настроек домена и убрать метаданные.
    Подготовить монофоническую запись. Клиентский таймер,
    MIME и имя файла не доказывают допустимость. Ошибка — InvalidMaterials.
    Тяжёлый разбор вызывающий выносит из цикла событий и транзакции БД.
    """
    if not 44 < len(content) <= MAX_RECORDING_BYTES:
        raise InvalidMaterials()
    if struct.unpack_from("<4sI4s", content) != (b"RIFF", len(content) - 8, b"WAVE"):
        raise InvalidMaterials()
    # Принимаем ограниченный вариант RIFF. Размеры секций проверяем до среза,
    # служебные секции пропускаем. Два источника звука или формата недопустимы.
    offset = 12
    has_format = False
    pcm = None
    while offset < len(content):
        if offset + 8 > len(content):
            raise InvalidMaterials()
        kind, size = struct.unpack_from("<4sI", content, offset)
        start = offset + 8
        end = start + size
        offset = end + size % 2
        if offset > len(content):
            raise InvalidMaterials()
        if kind == b"fmt ":
            if has_format or content[start:end] != PCM_FORMAT:
                raise InvalidMaterials()
            has_format = True
        elif kind == b"data":
            if not has_format or pcm is not None or not size or size % FRAME_BYTES:
                raise InvalidMaterials()
            pcm = content[start:end]
        elif kind not in (b"LIST", b"JUNK"):
            raise InvalidMaterials()
    if pcm is None or len(pcm) > MAX_PCM_BYTES:
        raise InvalidMaterials()
    if not any(pcm):
        raise SpeechUnclear()
    header = struct.pack("<4sI8sI16s4sI", b"RIFF", 36 + len(pcm), b"WAVEfmt ", 16, PCM_FORMAT, b"data", len(pcm))
    frames = len(pcm) // FRAME_BYTES
    return VoiceRecording(header + pcm, (frames * 1000 + SAMPLE_RATE - 1) // SAMPLE_RATE)


def input_photo_ids(raw_photo_ids: tuple[str, ...], limits: PhotoLimits) -> tuple[uuid.UUID, ...]:
    """Нормализовать до проверки повтора. Не принимать молча схлопнутые дубли."""
    if len(raw_photo_ids) > limits.max_count:
        raise InvalidMaterials()
    errors = []
    ids = parse_photo_ids(raw_photo_ids, limits, errors)
    if errors or len(ids) != len(raw_photo_ids):
        raise InvalidMaterials()
    return ids


def validate_inputs(
    access: PhotoAssistanceAccess,
    raw_photo_ids: tuple[str, ...],
    recording: VoiceRecording | None,
) -> SuggestionInputs:
    """Проверить разрешение режима, UUID, отсутствие повторов и свой предел.

    Без записи нужен хотя бы один снимок. С записью допустим пустой набор
    даже при заполненной галерее. Не отбрасывать лишние фото молча.
    Ошибки — AssistanceUnavailable и InvalidMaterials. Владение и допуск
    к обработке проверяются в транзакции приёма задания.
    """
    if recording is not None and (
        not recording.content or not 0 < recording.duration_ms <= MAX_RECORDING_SECONDS * 1000
    ):
        raise InvalidMaterials()
    ids = validate_selection(access, raw_photo_ids, with_voice=recording is not None)
    return SuggestionInputs(ids, recording)


def validate_selection(
    access: PhotoAssistanceAccess, raw_photo_ids: tuple[str, ...], *, with_voice: bool,
) -> tuple[uuid.UUID, ...]:
    """Повторная проверка прав не требует звука после его удаления."""
    if not with_voice:
        if not access.photo_allowed:
            raise AssistanceUnavailable()
        limits = PhotoLimits(1, access.max_photos)
    else:
        if not access.voice_allowed:
            raise AssistanceUnavailable()
        limits = PhotoLimits(0, access.max_photos_with_voice)

    if len(raw_photo_ids) > limits.max_count:
        # У продавца мог смениться тариф без изменения редакции настроек.
        raise InvalidMaterials(access=access)
    return input_photo_ids(raw_photo_ids, limits)
