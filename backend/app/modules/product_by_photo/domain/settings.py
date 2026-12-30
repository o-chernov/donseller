"""Настройки помощника. Их владелец — product_by_photo, редактор — администратор."""

from dataclasses import asdict, dataclass
from enum import StrEnum

from sqlalchemy import CheckConstraint, String, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column

from app.core.ai_models import ModelKey as DescriptionModelKey
from app.core.ai_models import Provider
from app.core.database import Base
from app.core.errors import AppError, ValidationFailed
from app.modules.catalog.domain.product import DESCRIPTION_MAX_LENGTH, DESCRIPTION_MIN_LENGTH
from app.modules.product_by_photo.domain.errors import InvalidSetting, SettingsChanged
from app.modules.product_by_photo.domain.tariff_policy import TariffPolicy, TariffPolicyRow
from app.modules.tariffs.domain.tariff import TARIFF_LIMITS, Tariff

# Верхняя граница размера одного задания. Рабочий предел задаёт политика тарифа.
MAX_JOB_PHOTOS = 5
# Один предел и для серверной проверки, и для таймера в форме.
MAX_RECORDING_SECONDS = 30
MAX_INSTRUCTION_LENGTH = 500
MAX_DAILY_LIMIT = 2_147_483_647  # INTEGER в PostgreSQL


class SpeechRoute(StrEnum):
    NONE = "none"
    DEEPSEEK_ASR = "deepseek_asr"

    @property
    def recipient(self) -> Provider | None:
        """Получатель аудио зависит от способа распознавания речи."""
        return {SpeechRoute.NONE: None, SpeechRoute.DEEPSEEK_ASR: Provider.DEEPSEEK}[self]


@dataclass(frozen=True)
class FailurePolicy:
    """Порог, скользящее окно и пауза меняются одной редакцией для всех тарифов."""

    failure_threshold: int = 2
    failure_window_seconds: int = 60
    pause_seconds: int = 60


MAX_FAILURES = 100
MAX_INTERVAL_SECONDS = 86_400


class QualityProfile(StrEnum):
    """Допустимые режимы качества. Вариант доступен только после проверки."""

    STANDARD = "standard"


class DescriptionStyle(StrEnum):
    """Стиль текста, независимый от формата запроса к исполнителю."""

    NEUTRAL = "neutral"
    CONCISE = "concise"


class AssistanceSettingsRow(Base):
    """Единственная общая редакция для всех городов. Создаётся миграцией."""

    __tablename__ = "product_assistance_settings"
    __table_args__ = (CheckConstraint("id = 1", name="singleton"),)

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=False)
    version: Mapped[int]
    enabled: Mapped[bool]
    fills: Mapped[int]
    descriptions: Mapped[int]
    transcriptions: Mapped[int]
    provider: Mapped[Provider | None]
    fallback_model: Mapped[DescriptionModelKey | None]
    failure_threshold: Mapped[int | None]
    failure_window_seconds: Mapped[int | None]
    pause_seconds: Mapped[int | None]
    model: Mapped[DescriptionModelKey]
    quality: Mapped[QualityProfile]
    style: Mapped[DescriptionStyle]
    target_length: Mapped[int]
    additional_instruction: Mapped[str] = mapped_column(String(MAX_INSTRUCTION_LENGTH))


@dataclass(frozen=True)
class DescriptionSettings:
    """Параметры, фиксируемые при приёме задания. Длина задаётся в символах.

    Дополнение администратора уточняет подачу, но не меняет перечень полей,
    проверки каталога или ограничения обработки данных.
    """

    model: DescriptionModelKey
    quality: QualityProfile
    style: DescriptionStyle
    target_length: int
    additional_instruction: str


@dataclass(frozen=True)
class ProjectLimits:
    """Общие пределы на сутки. Успешные заполнения и платные этапы считаются отдельно."""

    fills: int
    descriptions: int
    transcriptions: int


@dataclass(frozen=True)
class AssistanceSettings:
    """Снимок общей записи id = 1 и дочерних условий с уникальным ключом тарифа.

    version служит для защиты от одновременных правок. При первой миграции
    доступ выключен до проверки исполнителей и выбора квот. Секретов здесь нет.
    """

    version: int
    enabled: bool
    limits: ProjectLimits
    description: DescriptionSettings
    policies: tuple[TariffPolicy, ...]
    provider: Provider = Provider.DEEPSEEK
    fallback_model: DescriptionModelKey | None = None
    failures: FailurePolicy = FailurePolicy()


@dataclass(frozen=True)
class ModelOption:
    """Проверенный вариант для формы настроек без адреса, ключа и объекта клиента."""

    key: DescriptionModelKey
    label: str
    profiles: tuple[QualityProfile, ...]
    max_photos: int
    accepts_text_only: bool
    provider: Provider
    speech: SpeechRoute = SpeechRoute.NONE
    version: int = 1


@dataclass(frozen=True)
class AvailableModels:
    """Что поддерживает текущая сборка. Список задаёт сервер, а не форма."""

    descriptions: tuple[ModelOption, ...]
    transcription_available: bool
    ready: frozenset[DescriptionModelKey]

    def option(self, key: DescriptionModelKey | None) -> ModelOption | None:
        return next((model for model in self.descriptions if model.key == key), None)

    @property
    def generation_available(self) -> bool:
        return bool(self.ready)

    @property
    def voice_available(self) -> bool:
        """Для голосовой карточки нужны оба исполнителя."""
        return self.transcription_available and any(
            item.key in self.ready and item.speech != SpeechRoute.NONE for item in self.descriptions
        )


async def find_settings(session: AsyncSession, *, for_action: bool = False) -> AssistanceSettings:
    """Прочитать текущую редакцию с условиями тарифов без кеширования и записи."""
    if for_action:
        # Редактор первой меняет общую запись. Дождаться его до чтения обеих групп
        # и не дать переключить условия до фиксации резерва или начала этапа.
        await session.scalar(select(AssistanceSettingsRow.id).with_for_update(read=True))
    # Одна выборка исключает смешение двух редакций при параллельном сохранении.
    result = await session.execute(
        select(AssistanceSettingsRow, TariffPolicyRow)
        .outerjoin(TariffPolicyRow)
        .order_by(TariffPolicyRow.tariff)
        .execution_options(populate_existing=True)
    )
    rows = result.all()
    common = rows[0][0]
    defaults = FailurePolicy()
    return AssistanceSettings(
        provider=common.provider or Provider.DEEPSEEK,
        fallback_model=common.fallback_model,
        failures=FailurePolicy(
            common.failure_threshold or defaults.failure_threshold,
            common.failure_window_seconds or defaults.failure_window_seconds,
            common.pause_seconds or defaults.pause_seconds,
        ),
        version=common.version,
        enabled=common.enabled,
        limits=ProjectLimits(common.fills, common.descriptions, common.transcriptions),
        description=DescriptionSettings(
            common.model, common.quality, common.style, common.target_length,
            common.additional_instruction,
        ),
        policies=tuple(
            TariffPolicy(
                row.tariff, row.photo_allowed, row.max_photos, row.voice_allowed,
                row.max_photos_with_voice, row.daily_fill_limit,
            )
            for _, row in rows if row is not None
        ),
    )


def validate_settings(settings: AssistanceSettings, available: AvailableModels) -> None:
    """Проверить все группы до записи или предпросмотра.

    Учесть независимые пределы снимков, возможности галереи и исполнителя,
    работу без фото, положительные квоты включённых действий и границы текста.
    Неизвестный ключ или неверная комбинация дают ValidationFailed по полям.
    """
    errors: list[AppError] = []

    def check_range(field: str, value: int, low: int, high: int) -> None:
        if not low <= value <= high:
            errors.append(InvalidSetting(field, "range", minimum=low, maximum=high))

    description = settings.description
    model = available.option(description.model)
    if model is None or model.provider != settings.provider:
        errors.append(InvalidSetting("model", "choice"))
    elif description.quality not in model.profiles:
        errors.append(InvalidSetting("quality", "choice"))
    fallback = available.option(settings.fallback_model)
    if settings.fallback_model and (
        not fallback or fallback.provider != settings.provider or fallback == model
        or description.quality not in fallback.profiles
        or (settings.enabled and fallback.key not in available.ready)
    ):
        errors.append(InvalidSetting("fallback_model", "choice"))
    policy_limits = settings.failures
    check_range("failure_threshold", policy_limits.failure_threshold, 1, MAX_FAILURES)
    check_range("failure_window_seconds", policy_limits.failure_window_seconds, 1, MAX_INTERVAL_SECONDS)
    check_range("pause_seconds", policy_limits.pause_seconds, 1, MAX_INTERVAL_SECONDS)
    if description.style not in DescriptionStyle:
        errors.append(InvalidSetting("style", "choice"))
    check_range("target_length", description.target_length, DESCRIPTION_MIN_LENGTH, DESCRIPTION_MAX_LENGTH)
    if len(description.additional_instruction) > MAX_INSTRUCTION_LENGTH:
        errors.append(InvalidSetting("additional_instruction", "length", maximum=MAX_INSTRUCTION_LENGTH))

    policies = settings.policies
    if len(policies) != len(Tariff) or {policy.tariff for policy in policies} != set(Tariff):
        raise ValidationFailed([InvalidSetting(None, "form")])
    # Неподключённые возможности можно подготовить при выключенном помощнике.
    if settings.enabled and description.model not in available.ready:
        errors.append(InvalidSetting("enabled", "generation"))
    active = settings.enabled and any(policy.photo_allowed or policy.voice_allowed for policy in policies)
    voice = settings.enabled and any(policy.voice_allowed for policy in policies)
    check_range("fills", settings.limits.fills, int(active), MAX_DAILY_LIMIT)
    check_range("descriptions", settings.limits.descriptions, int(active), MAX_DAILY_LIMIT)
    check_range("transcriptions", settings.limits.transcriptions, int(voice), MAX_DAILY_LIMIT)
    for policy in policies:
        prefix = f"{policy.tariff}_"
        maximum = min(MAX_JOB_PHOTOS, TARIFF_LIMITS[policy.tariff].max_product_photos)
        if model:
            maximum = min(maximum, model.max_photos)
        check_range(prefix + "max_photos", policy.max_photos, 1, maximum)
        check_range(prefix + "max_photos_with_voice", policy.max_photos_with_voice, 0, maximum)
        requires_limit = settings.enabled and (policy.photo_allowed or policy.voice_allowed)
        check_range(prefix + "daily_fill_limit", policy.daily_fill_limit, int(requires_limit), MAX_DAILY_LIMIT)
        if policy.voice_allowed:
            if model and not model.accepts_text_only:
                errors.append(InvalidSetting(prefix + "voice_allowed", "text_only"))
            elif settings.enabled and model and (
                not available.transcription_available or model.speech == SpeechRoute.NONE
            ):
                errors.append(InvalidSetting(prefix + "voice_allowed", "speech"))
    if errors:
        raise ValidationFailed(errors)


async def replace_settings(
    session: AsyncSession, settings: AssistanceSettings, available: AvailableModels
) -> None:
    """Повторно проверить условия и сохранить всю редакцию в транзакции сервиса.

    Сравнить version с текущей записью при записи. При конфликте отклонить
    все изменения с SettingsChanged. Сроки Pro и расход продавцов не затрагивать.
    """
    validate_settings(settings, available)
    changed = await session.scalar(
        update(AssistanceSettingsRow)
        .where(AssistanceSettingsRow.id == 1, AssistanceSettingsRow.version == settings.version)
        .values(
            version=AssistanceSettingsRow.version + 1,
            enabled=settings.enabled,
            provider=settings.provider,
            fallback_model=settings.fallback_model,
            **asdict(settings.failures),
            **asdict(settings.limits),
            **asdict(settings.description),
        )
        .returning(AssistanceSettingsRow.id)
    )
    if changed is None:
        raise SettingsChanged()
    for policy in settings.policies:
        updated = await session.scalar(
            update(TariffPolicyRow)
            .where(TariffPolicyRow.tariff == policy.tariff)
            .values(
                photo_allowed=policy.photo_allowed,
                max_photos=policy.max_photos,
                voice_allowed=policy.voice_allowed,
                max_photos_with_voice=policy.max_photos_with_voice,
                daily_fill_limit=policy.daily_fill_limit,
            )
            .returning(TariffPolicyRow.tariff)
        )
        if updated is None:
            raise SettingsChanged()
