"""Единый список подключений для сайта и воркера. Секреты остаются в фабрике."""

from dataclasses import asdict

from app.core.ai_models import PROFILES, connection_for
from app.modules.product_by_photo.domain.availability import Route
from app.modules.product_by_photo.domain.errors import ProviderUnavailable
from app.modules.product_by_photo.domain.product_describer import ProductDescriber
from app.modules.product_by_photo.domain.settings import (
    AvailableModels,
    DescriptionModelKey,
    ModelOption,
    Provider,
    QualityProfile,
    SpeechRoute,
)
from app.modules.product_by_photo.domain.speech_transcriber import SpeechTranscriber
from app.modules.product_by_photo.features.process_job.compatible_description import (
    OpenAICompatibleProductDescriber as DescriptionAdapter,
)
from app.modules.product_by_photo.features.process_job.deepseek_speech import (
    DeepSeekSpeechTranscriber as SpeechAdapter,
)


def _options() -> tuple[ModelOption, ...]:
    """Доступные помощнику режимы дополняют общие сведения о подключении."""
    return tuple(
        ModelOption(
            profile.key, profile.label, (QualityProfile.STANDARD,), profile.max_photos,
            profile.key == DescriptionModelKey.PRIMARY, profile.provider,
            SpeechRoute.DEEPSEEK_ASR if profile.key == DescriptionModelKey.PRIMARY else SpeechRoute.NONE,
            profile.version,
        )
        for profile in PROFILES
    )


def available_models() -> AvailableModels:
    """Проверить допуск и наличие клиентов локально. Голос Яндекса пока не испытан."""
    options = _options()
    ready = frozenset(
        item.key for item in options if connection_for(item.key) and DescriptionAdapter.is_installed()
    )
    return AvailableModels(
        descriptions=options, ready=ready,
        transcription_available=DescriptionModelKey.PRIMARY in ready and SpeechAdapter.is_installed(),
    )


def get_describer(route: Route) -> ProductDescriber:
    """Собрать ровно одну разрешённую пару. Не использовать ключ альтернативного подключения."""
    available = available_models()
    option = available.option(route.model)
    connection = connection_for(route.model)
    if not connection or not option or route.model not in available.ready or not route.compatible(option):
        raise ProviderUnavailable()
    return DescriptionAdapter(**asdict(connection))


def get_transcriber(route: Route) -> SpeechTranscriber:
    """Вызывается только для зафиксированного в задании прямого распознавания."""
    models = available_models()
    connection = connection_for(route.model)
    if (
        not connection or route.provider != Provider.DEEPSEEK or route.speech != SpeechRoute.DEEPSEEK_ASR
        or not models.voice_available
        or not any(route.compatible(option) and option.key in models.ready for option in models.descriptions)
    ):
        raise ProviderUnavailable()
    return SpeechAdapter(
        api_key=connection.api_key, timeout_seconds=connection.timeout_seconds, base_url=connection.base_url,
    )
