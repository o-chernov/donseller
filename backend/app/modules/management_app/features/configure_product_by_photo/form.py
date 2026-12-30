"""Перевод между полями формы и одной редакцией условий помощника."""

from enum import StrEnum
from typing import TypeVar

from app.core.errors import AppError, ValidationFailed
from app.core.text_input import clean_multiline
from app.modules.product_by_photo.domain.errors import InvalidSetting
from app.modules.product_by_photo.domain.settings import (
    AssistanceSettings,
    DescriptionModelKey,
    DescriptionSettings,
    DescriptionStyle,
    FailurePolicy,
    ProjectLimits,
    Provider,
    QualityProfile,
)
from app.modules.product_by_photo.domain.tariff_policy import TariffPolicy
from app.modules.tariffs.domain.tariff import Tariff

Choice = TypeVar("Choice", bound=StrEnum)


def settings_values(settings: AssistanceSettings) -> dict[str, str]:
    """Один набор разрешённых имён для редактирования, сравнения и подтверждения."""
    description = settings.description
    values = {
        "version": str(settings.version),
        "enabled": "1" if settings.enabled else "",
        "fills": str(settings.limits.fills),
        "descriptions": str(settings.limits.descriptions),
        "transcriptions": str(settings.limits.transcriptions),
        "model": description.model.value,
        "provider": settings.provider.value,
        "fallback_model": str(settings.fallback_model or ""),
        "failure_threshold": str(settings.failures.failure_threshold),
        "failure_window_seconds": str(settings.failures.failure_window_seconds),
        "pause_seconds": str(settings.failures.pause_seconds),
        "quality": description.quality.value,
        "style": description.style.value,
        "target_length": str(description.target_length),
        "additional_instruction": description.additional_instruction,
    }
    for policy in settings.policies:
        prefix = f"{policy.tariff}_"
        values[prefix + "photo_allowed"] = "1" if policy.photo_allowed else ""
        values[prefix + "max_photos"] = str(policy.max_photos)
        values[prefix + "voice_allowed"] = "1" if policy.voice_allowed else ""
        values[prefix + "max_photos_with_voice"] = str(policy.max_photos_with_voice)
        values[prefix + "daily_fill_limit"] = str(policy.daily_fill_limit)
    return values


def read_settings(values: dict[str, str]) -> AssistanceSettings:
    """Собрать ошибки типов по полям. Допустимые сочетания проверяет домен."""
    errors: list[AppError] = []

    def number(field: str) -> int:
        value = values.get(field, "").strip()
        if not (value.isascii() and value.isdecimal() and len(value) <= 10):
            errors.append(InvalidSetting(None if field == "version" else field, "number"))
            return 0
        return int(value)

    def toggle(field: str) -> bool:
        value = values.get(field, "")
        if value not in ("1", ""):
            errors.append(InvalidSetting(field, "choice"))
        return value == "1"

    def choice(field: str, options: type[Choice]) -> Choice:
        try:
            return options(values.get(field, ""))
        except ValueError:
            errors.append(InvalidSetting(field, "choice"))
            # Временное значение для сбора остальных ошибок. Ниже отклоним всю форму.
            return next(iter(options))

    proposed = AssistanceSettings(
        version=number("version"),
        enabled=toggle("enabled"),
        provider=choice("provider", Provider),
        fallback_model=choice("fallback_model", DescriptionModelKey) if values.get("fallback_model") else None,
        failures=FailurePolicy(
            number("failure_threshold"), number("failure_window_seconds"), number("pause_seconds"),
        ),
        limits=ProjectLimits(number("fills"), number("descriptions"), number("transcriptions")),
        description=DescriptionSettings(
            model=choice("model", DescriptionModelKey),
            quality=choice("quality", QualityProfile),
            style=choice("style", DescriptionStyle),
            target_length=number("target_length"),
            additional_instruction=clean_multiline(values.get("additional_instruction", "")),
        ),
        policies=tuple(
            TariffPolicy(
                tariff=tariff,
                photo_allowed=toggle(f"{tariff}_photo_allowed"),
                max_photos=number(f"{tariff}_max_photos"),
                voice_allowed=toggle(f"{tariff}_voice_allowed"),
                max_photos_with_voice=number(f"{tariff}_max_photos_with_voice"),
                daily_fill_limit=number(f"{tariff}_daily_fill_limit"),
            )
            for tariff in Tariff
        ),
    )
    if errors:
        raise ValidationFailed(errors)
    return proposed
