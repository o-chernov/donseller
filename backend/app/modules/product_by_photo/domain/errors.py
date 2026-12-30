"""Безопасные причины отказа. В параметры не попадают материалы и ошибки облака."""

from enum import StrEnum

from app.core.errors import AppError


class InvalidSetting(AppError):
    """Некорректное поле настроек. Содержимое поля не возвращаем в параметрах."""

    code = "PRODUCT_BY_PHOTO_INVALID_SETTING"
    status_code = 400

    def __init__(self, field: str | None, reason: str, **limits: int) -> None:
        super().__init__(reason=reason, **limits)
        self.field = field


class SettingsChanged(AppError):
    """Обновить устаревшие условия с сохранением введённых значений."""

    code = "PRODUCT_BY_PHOTO_SETTINGS_CHANGED"
    status_code = 409


class AssistanceUnavailable(AppError):
    """Режим недоступен. Предложить разрешённый способ или ручной ввод."""

    code = "PRODUCT_BY_PHOTO_UNAVAILABLE"
    status_code = 403


class InvalidMaterials(AppError):
    """Исправить набор вложений до повторной отправки."""

    code = "PRODUCT_BY_PHOTO_INVALID_MATERIALS"
    status_code = 400


class DailyLimitReached(AppError):
    """Дождаться обновления лимита. Вход API добавляет Retry-After."""

    code = "PRODUCT_BY_PHOTO_DAILY_LIMIT_REACHED"
    status_code = 429


class RequestLimitReached(AppError):
    """Слишком частый запуск или опрос с одного адреса."""

    code = "PRODUCT_BY_PHOTO_REQUEST_LIMIT_REACHED"
    status_code = 429


class ActionExpired(AppError):
    """Действие формы нужно обновить, сохранив обычные поля."""

    code = "PRODUCT_BY_PHOTO_ACTION_EXPIRED"
    status_code = 400


class JobUnavailable(AppError):
    """Чужое, отсутствующее и истёкшее задание выглядят одинаково."""

    code = "PRODUCT_BY_PHOTO_JOB_UNAVAILABLE"
    status_code = 404


class RequestKeyConflict(AppError):
    """Материалы изменились. Нужно новое осознанное действие продавца."""

    code = "PRODUCT_BY_PHOTO_REQUEST_KEY_CONFLICT"
    status_code = 409


class SpeechUnclear(AppError):
    """Нужна новая запись. Не заменять неразобранную речь анализом одних фото."""

    code = "PRODUCT_BY_PHOTO_SPEECH_UNCLEAR"
    status_code = 400


class SuggestionUnavailable(AppError):
    """Уточнить сведения о товаре или заполнить поля вручную."""

    code = "PRODUCT_BY_PHOTO_SUGGESTION_UNAVAILABLE"
    status_code = 422


class MaterialRisk(SuggestionUnavailable):
    """Нельзя предложить поля или отнести риск к одному снимку."""

    code = "PRODUCT_BY_PHOTO_MATERIAL_RISK"


class VoiceRisk(MaterialRisk):
    """Предложить новую диктовку, снимки не отмечать."""

    code = "PRODUCT_BY_PHOTO_VOICE_RISK"


class PhotoRisk(MaterialRisk):
    """Индексы проверены по набору продавца. В форму отдаём только первый."""

    code = "PRODUCT_BY_PHOTO_PHOTO_RISK"

    def __init__(self, indices: tuple[int, ...]) -> None:
        super().__init__(photo_index=indices[0])
        self.indices = indices


class FailureKind(StrEnum):
    """Безопасные сигналы для учёта доступности без HTTP и текста ответа."""

    TECHNICAL = "technical"
    CONNECTION = "connection"
    QUOTA = "quota"
    CONFIGURATION = "configuration"
    OUTAGE = "outage"


class ProviderUnavailable(AppError):
    """Продолжить вручную или попробовать позже. Внешний ответ не раскрывается."""

    code = "PRODUCT_BY_PHOTO_PROVIDER_UNAVAILABLE"
    status_code = 503

    def __init__(self, kind: FailureKind = FailureKind.TECHNICAL, delay: int = 0) -> None:
        super().__init__()
        self.kind = kind
        self.delay = delay
