"""Допустимость подсказки. Не меняет товар, решение модератора или права продавца."""

import re
import unicodedata
from uuid import UUID

from app.core.text_input import clean_single_line
from app.modules.product_by_photo.domain.errors import MaterialRisk, PhotoRisk, SuggestionUnavailable, VoiceRisk
from app.modules.product_by_photo.domain.product_describer import (
    DescriptionRequest,
    DescriptionResult,
    MaterialSignal,
    MaterialStatus,
    ProductSuggestion,
    RiskReason,
    RiskSource,
    validate_suggestion,
)
from app.modules.product_by_photo.domain.speech_transcriber import SpokenDetails

# Второй рубеж для текста. Учитываем разделители диктовки и разрыв между полями.
# Телефон без контекста отличаем от цены, размеров и обычного номера артикула.
_CONTACT = re.compile(
    r"@\s*[\w-]+|\b(?:https?://|www\.|(?:t|wa)\s*\.\s*me/|vk\.com/)"
    r"|\b(?:тел(?:ефон)?|звоните|контакт|пишите|ватсап|телеграм)\b(?:[.:\s+()-]*\d){6}"
    r"|\b(?:паспорт(?:а)?(?! изделия)|снилс|инн|фио|дата рождения|номер карты|пароль)\b"
    r"|\b(?:код (?:из смс|подтверждения|доступа)|смс[- ]код)\b"
    r"|\b(?:адрес|улица|ул\.|проспект|переулок|пер\.)\s*[:,-]?\s+[а-яa-z]"
    r"|\b(?:кв\.|квартира)\s*\d"
)
_NUMBER = re.compile(r"(?<!\d)\+?\d(?:[\s.()‐‑–—-]*\d){9,18}(?!\d)")
_ITEM_NUMBER = re.compile(r"\b(?:арт\.?|артикул|штрихкод|модель|sku|код товара)\s*[:№-]?\s*$")


def _sensitive(text: str) -> bool:
    """Эвристика для явных признаков. Не заменяет оценку набора и проверку человеком."""
    text = clean_single_line(unicodedata.normalize("NFKC", text)).casefold()
    if _CONTACT.search(text):
        return True
    for match in _NUMBER.finditer(text):
        value = match.group()
        if value.startswith("+"):
            return True
        if _ITEM_NUMBER.search(text[:match.start()]) or re.match(
            r"\s*(?:₽|руб\b|рублей\b|мм\b|см\b)", text[match.end():]
        ):
            continue
        return True
    return False


def check_dictation(details: SpokenDetails | None) -> None:
    """Остановить передачу распознанного текста до оплаты описания."""
    if details is not None and _sensitive(details.text):
        raise VoiceRisk()


def _reject_signals(signals: tuple[MaterialSignal, ...], request: DescriptionRequest) -> None:
    """Проверить все источники до назначения хотя бы одного снимка на разбор."""
    if not signals:
        raise SuggestionUnavailable()
    indices = set()
    for signal in signals:
        if not (
            isinstance(signal, MaterialSignal) and isinstance(signal.reason, RiskReason)
            and isinstance(signal.source, RiskSource)
        ):
            raise SuggestionUnavailable()
        if signal.source == RiskSource.PHOTO:
            if type(signal.index) is not int or not 1 <= signal.index <= len(request.photos):
                raise SuggestionUnavailable()
            indices.add(signal.index)
        elif signal.index is not None or (signal.source == RiskSource.AUDIO and request.details is None):
            raise SuggestionUnavailable()
    if indices:
        raise PhotoRisk(tuple(sorted(indices)))
    if all(signal.source == RiskSource.AUDIO for signal in signals):
        raise VoiceRisk()
    raise MaterialRisk()


def decide_material_use(result: DescriptionResult, request: DescriptionRequest) -> ProductSuggestion:
    """Принять только явно допустимый результат, даже от локального исполнителя."""
    if not isinstance(result, DescriptionResult) or not isinstance(result.signals, tuple):
        raise SuggestionUnavailable()
    product = result.product
    if result.status is MaterialStatus.RISK and product is None:
        _reject_signals(result.signals, request)
    if result.status is not MaterialStatus.CLEAR or result.signals or not isinstance(product, ProductSuggestion):
        raise SuggestionUnavailable()
    if (
        not isinstance(product.name, str | None) or not isinstance(product.description, str | None)
        or not isinstance(product.category_id, UUID | None)
    ):
        raise SuggestionUnavailable()
    name, body = product.name or "", product.description or ""
    if _sensitive(f"{name} {body}") or _sensitive(f"{body} {name}"):
        # По сгенерированным полям нельзя установить, на каком фото был контакт.
        raise MaterialRisk()
    return validate_suggestion(product, request.categories, details=request.details)
