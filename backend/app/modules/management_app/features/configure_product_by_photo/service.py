"""Управление помощником в разделе каталога без обращения к облачным клиентам."""

from dataclasses import dataclass, replace
from datetime import UTC, datetime

from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.product_by_photo.domain.access import AssistanceForm, assistance_form
from app.modules.product_by_photo.domain.availability import allow_reconfigured_provider, read_health
from app.modules.product_by_photo.domain.errors import FailureKind
from app.modules.product_by_photo.domain.product_describer import description_instruction
from app.modules.product_by_photo.domain.settings import (
    AssistanceSettings,
    AvailableModels,
    find_settings,
    replace_settings,
    validate_settings,
)
from app.modules.product_by_photo.domain.usage import Counter, ProjectUsage, find_project_usage
from app.modules.tariffs.domain.tariff import TARIFF_LIMITS, SellerTariff, Tariff


@dataclass(frozen=True)
class Incident:
    """Администратору доступны только область, безопасная причина и срок паузы."""

    scope: str
    reason: FailureKind
    retry_at: datetime | None


@dataclass(frozen=True)
class SettingsPage:
    """Настройки, разрешённые варианты и расход за сутки для администратора."""

    settings: AssistanceSettings
    available: AvailableModels
    usage: ProjectUsage
    incidents: tuple[Incident, ...]


@dataclass(frozen=True)
class TariffPreview:
    """Вид блока на тарифе при предложенных настройках без списания квоты."""

    tariff: Tariff
    form: AssistanceForm | None


@dataclass(frozen=True)
class SettingsPreview:
    """Проверяемая редакция, текст указания и примеры возможностей тарифов."""

    proposed: AssistanceSettings
    instruction: str
    tariffs: tuple[TariffPreview, ...]


async def load_settings(
    session: AsyncSession, available: AvailableModels, now: datetime
) -> SettingsPage:
    """Прочитать редакцию и расход с резервами. Данные исполнителей даёт сборка."""
    health = await read_health(session)
    incidents = tuple(
        Incident(row.scope, row.reason, row.probe_until or row.retry_at)
        for row in health.values() if row.reason
    )
    page = SettingsPage(
        await find_settings(session), available, await find_project_usage(session, now), incidents
    )
    # До чтения тела формы отпускаем и соединение, и транзакцию проверки входа.
    await session.commit()
    return page


def preview_settings(
    proposed: AssistanceSettings, available: AvailableModels, usage: ProjectUsage
) -> SettingsPreview:
    """Проверить условия и показать изменения до сохранения без платных вызовов.

    Вычислить доступ тем же правилом, что в кабинете. Ошибки полей вернуть
    через ValidationFailed. Не менять настройки, назначения Pro или расход.
    """
    validate_settings(proposed, available)
    # Когда помощник выключен, показать будущий вид блока при включении.
    example = replace(proposed, enabled=True)
    return SettingsPreview(
        proposed=proposed,
        instruction=(
            description_instruction(proposed.description) + "\n" + proposed.description.additional_instruction
        ).strip(),
        tariffs=tuple(
            TariffPreview(
                tariff,
                assistance_form(
                    SellerTariff(tariff, TARIFF_LIMITS[tariff]), example, usage, Counter(0, 0)
                ),
            )
            for tariff in Tariff
        ),
    )


async def save_settings(
    session: AsyncSession, proposed: AssistanceSettings, available: AvailableModels
) -> None:
    """После подтверждения сохранить общую запись и все тарифы одним commit.

    Передать проверку условий и версии в replace_settings. При SettingsChanged
    не перезаписывать свежую редакцию. Повтор старой формы безопасен.
    """
    # При конфликте повторная загрузка снимка не должна фиксировать часть правок.
    async with session.begin_nested():
        previous = await find_settings(session)
        await replace_settings(session, proposed, available)
        if proposed.enabled and not previous.enabled:
            await allow_reconfigured_provider(session, proposed.provider, datetime.now(UTC))
    await session.commit()
