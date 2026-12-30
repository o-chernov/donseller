"""Преобразование материалов и ответа для подсказки продавцу."""

import json

from app.core.compatible_ai import CompatibleAIClient, InvalidModelReply, ModelUnavailable
from app.modules.product_by_photo.domain.errors import FailureKind, ProviderUnavailable, SuggestionUnavailable
from app.modules.product_by_photo.domain.product_describer import (
    DescriptionRequest,
    DescriptionResult,
    MaterialSignal,
    MaterialStatus,
    ProductDescriber,
    ProductSuggestion,
    RiskReason,
    RiskSource,
    description_instruction,
)
from app.modules.product_by_photo.features.process_job.provider_errors import unavailable


def _instruction(request: DescriptionRequest) -> str:
    """Передать локальные номера категорий и байты копий без UUID и адресов хранилища."""
    categories = {str(i): item.name for i, item in enumerate(request.categories, start=1)}
    return (
        description_instruction(request.settings)
        + '\nВерни ровно один объект JSON с полями status, signals, product. '
        'При риске status="risk", product=null, signals — непустой список объектов '
        '{"reason":"possible_contact","source":"photo","index":1}. '
        'Допустимые reason — ' + ', '.join(RiskReason) + '. '
        'source=photo для конкретного снимка (index — номер с 1 в порядке запроса), '
        'audio для речи или set для всего набора (оба с index=null). '
        'При сомнении или неясном товаре status="uncertain", signals=[], product=null. '
        'Только при отсутствии риска status="clear", signals=[], product — объект '
        'с полями name, category_id, description. Значения — строки или null. '
        'Для category_id выбери только строковый ключ '
        'из справочника. Если подходящей категории нет, верни null. Справочник JSON — '
        + json.dumps(categories, ensure_ascii=False)
    )


def _signal(data: object) -> MaterialSignal:
    if not isinstance(data, dict) or data.keys() != {"reason", "source", "index"}:
        raise SuggestionUnavailable()
    return MaterialSignal(RiskReason(data["reason"]), RiskSource(data["source"]), data["index"])


def _product(data: object, request: DescriptionRequest) -> ProductSuggestion | None:
    if data is None:
        return None
    if (
        not isinstance(data, dict) or data.keys() != {"name", "category_id", "description"}
        or any(not isinstance(value, str | None) for value in data.values())
    ):
        raise SuggestionUnavailable()
    categories = {str(i): item.id for i, item in enumerate(request.categories, start=1)}
    key = data["category_id"]
    if key is not None and key not in categories:
        raise SuggestionUnavailable()
    return ProductSuggestion(data["name"], categories.get(key), data["description"])


def _parse_suggestion(data: dict, request: DescriptionRequest) -> DescriptionResult:
    """Проверить структуру на границе API. Смысл сочетаний проверяет домен."""
    try:
        if (
            data.keys() != {"status", "signals", "product"}
            or not isinstance(data["signals"], list)
        ):
            raise SuggestionUnavailable()
        return DescriptionResult(
            MaterialStatus(data["status"]), tuple(_signal(item) for item in data["signals"]),
            _product(data["product"], request),
        )
    except (TypeError, ValueError, RecursionError):
        raise SuggestionUnavailable() from None


class OpenAICompatibleProductDescriber(ProductDescriber):
    """Предложить поля по выбранным материалам. Без прямой зависимости от пакета SDK."""

    is_installed = staticmethod(CompatibleAIClient.is_installed)

    def __init__(
        self, *, api_key: str, timeout_seconds: float, base_url: str, model: str, project: str | None = None,
    ) -> None:
        self._client = CompatibleAIClient(
            api_key=api_key, timeout_seconds=timeout_seconds, base_url=base_url, model=model, project=project,
        )

    def suggest(self, request: DescriptionRequest) -> DescriptionResult:
        """Один вызов без инструментов и повторов. В ошибке нет ответа исполнителя."""
        data = {"style": request.settings.additional_instruction}
        if request.details:
            data["audio"] = request.details.text
        try:
            result = self._client.complete(_instruction(request), data, request.photos)
        except InvalidModelReply:
            raise SuggestionUnavailable() from None
        except ModelUnavailable as error:
            if error.status is not None:
                raise unavailable(error.status, error.delay) from None
            if error.connection:
                raise ProviderUnavailable(FailureKind.CONNECTION) from None
            raise ProviderUnavailable() from None
        return _parse_suggestion(result, request)
