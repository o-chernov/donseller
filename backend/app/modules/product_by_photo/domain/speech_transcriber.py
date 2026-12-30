"""Контракт распознавания речи. Домену не нужны протокол облака и его клиент."""

from abc import ABC, abstractmethod
from dataclasses import dataclass, field


@dataclass(frozen=True)
class VoiceRecording:
    """Проверенная монофоническая запись до 30 секунд, без исходных метаданных."""

    content: bytes = field(repr=False)
    duration_ms: int


@dataclass(frozen=True)
class SpokenDetails:
    """Результат только в памяти воркера между распознаванием и описанием.

    Не входит в результат задания, форму, событие, журналы и состояние Celery.
    """

    text: str = field(repr=False)


class SpeechTranscriber(ABC):
    """Синхронный исполнитель одного распознавания с ограниченным сроком ожидания."""

    @abstractmethod
    def transcribe(self, recording: VoiceRecording) -> SpokenDetails:
        """Получить сведения о товаре без сохранения записи или распознанного текста.

        Тишина или неразборчивая речь дают SpeechUnclear. Недоступность
        исполнителя даёт ProviderUnavailable. Не повторять вызов самостоятельно.
        """
        raise NotImplementedError
