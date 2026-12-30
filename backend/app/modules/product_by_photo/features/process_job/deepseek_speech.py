"""Адаптер распознавания DeepSeek. Только здесь допустим прямой импорт httpx.

Сетевой формат аудио и авторизация изолированы от формирования описания.
Исполнитель не зависит от клиента, выбранного для изображений.
"""

import math
from importlib.util import find_spec

from app.modules.product_by_photo.domain.errors import ProviderUnavailable, SpeechUnclear
from app.modules.product_by_photo.domain.speech_transcriber import (
    SpeechTranscriber,
    SpokenDetails,
    VoiceRecording,
)
from app.modules.product_by_photo.features.process_job.provider_errors import unavailable


class DeepSeekSpeechTranscriber(SpeechTranscriber):
    """Синхронный исполнитель распознавания одной короткой записи."""

    @staticmethod
    def is_installed() -> bool:
        """Проверить наличие транспорта без создания клиента."""
        return find_spec("httpx") is not None

    def __init__(self, *, api_key: str, timeout_seconds: float, base_url: str = "https://api.deepseek.com") -> None:
        """Принять секрет от сборки. Клиент с проверкой TLS и ограничением времени.

        Не загружать библиотеку на старте приложения. Исключить скрытые
        повторы и запись содержимого запроса в диагностике.
        """
        if not api_key.strip() or not math.isfinite(timeout_seconds) or timeout_seconds <= 0:
            raise ValueError("Для распознавания нужны ключ и положительный таймаут")
        self._api_key = api_key.strip()
        self._base_url = base_url
        self._timeout_seconds = timeout_seconds

    def transcribe(self, recording: VoiceRecording) -> SpokenDetails:
        """Отправить проверенный файл одним запросом в API распознавания.

        Не сохранять исходник или текст. Перевести отсутствие речи в SpeechUnclear,
        сетевую ошибку в ProviderUnavailable. Не запускать формирование карточки.
        """
        try:
            import httpx
        except ImportError:
            raise ProviderUnavailable() from None

        try:
            with httpx.Client(timeout=self._timeout_seconds, follow_redirects=False, trust_env=False) as client:
                response = client.post(
                    self._base_url + "/v1/tools/asr",
                    headers={"Authorization": "Bearer " + self._api_key},
                    files={"file": ("speech.wav", recording.content, "audio/wav")},
                )
                response.raise_for_status()
                data = response.json()
        except httpx.HTTPStatusError as error:
            response = error.response
            if response.status_code in (400, 413, 422):
                raise SpeechUnclear() from None
            raise unavailable(response.status_code, response.headers.get("retry-after"), speech=True) from None
        except (httpx.HTTPError, ValueError, RecursionError):
            raise ProviderUnavailable() from None
        if not isinstance(data, dict) or not isinstance(data.get("text"), str):
            raise ProviderUnavailable()
        text = data["text"].strip()
        if not text:
            raise SpeechUnclear()
        if len(text) > 4000 or "\x00" in text:
            raise ProviderUnavailable()
        return SpokenDetails(text)
