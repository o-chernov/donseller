"""Одна политика доступа для формы, приёма запроса и перепроверки воркером."""

import uuid
from dataclasses import dataclass, replace
from datetime import datetime

from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.auth.domain.user import User, UserRole, is_user_blocked
from app.modules.catalog.domain.trade_point import ensure_can_add_products, find_seller_trade_point
from app.modules.product_by_photo.domain.availability import read_health, select_route
from app.modules.product_by_photo.domain.errors import AssistanceUnavailable
from app.modules.product_by_photo.domain.settings import (
    MAX_JOB_PHOTOS,
    MAX_RECORDING_SECONDS,
    AssistanceSettings,
    AvailableModels,
    Provider,
    find_settings,
)
from app.modules.product_by_photo.domain.usage import (
    Counter,
    ProjectUsage,
    find_project_usage,
    find_seller_usage,
)
from app.modules.tariffs.domain.tariff import TARIFF_LIMITS, SellerTariff, Tariff, find_seller_tariff


@dataclass(frozen=True)
class PhotoAssistanceAccess:
    """Возможности продавца и доступный ему остаток без общих счётчиков проекта.

    Разрешение тарифа и временное исчерпание квоты различны. Собственный
    резерв задания при повторной проверке не должен запрещать его выполнение.
    """

    settings_version: int
    photo_allowed: bool
    max_photos: int
    voice_allowed: bool
    max_photos_with_voice: int
    remaining_fills: int
    remaining_voice_fills: int
    resets_at: datetime


@dataclass(frozen=True)
class AssistanceBenefits:
    """Только фактические преимущества для пояснения с замком в форме."""

    max_photos: int | None
    voice: bool
    max_photos_with_voice: int | None


@dataclass(frozen=True)
class AssistanceForm:
    """Условия для нового товара. При равных возможностях пояснение отсутствует."""

    access: PhotoAssistanceAccess
    benefits: AssistanceBenefits | None
    recipient: Provider
    max_recording_seconds: int = MAX_RECORDING_SECONDS
    photo_paused: bool = False
    voice_paused: bool = False


def resolve_photo_assistance(
    tariff: SellerTariff,
    settings: AssistanceSettings,
    project: ProjectUsage,
    seller: Counter,
) -> PhotoAssistanceAccess:
    """Выбрать строку по тарифу и вычислить фактические права и остатки.

    При выключенной функции или неизвестном тарифе закрыть оба режима.
    Учесть независимые лимиты и резервы, ограничить остаток снизу нулём.
    Исчерпание распознаваний не блокирует запросы только по снимкам.
    """
    policy = next((p for p in settings.policies if p.tariff == tariff.tariff), None)
    if not settings.enabled or not policy:
        return PhotoAssistanceAccess(settings.version, False, 0, False, 0, 0, 0, project.resets_at)

    gallery = tariff.limits.max_product_photos
    photos = min(gallery, policy.max_photos) if policy.photo_allowed else 0
    voice_photos = min(gallery, policy.max_photos_with_voice) if policy.voice_allowed else 0
    remaining = min(
        seller.remaining(policy.daily_fill_limit),
        project.fills.remaining(settings.limits.fills),
        project.descriptions.remaining(settings.limits.descriptions),
    )
    voice_remaining = (
        min(remaining, project.transcriptions.remaining(settings.limits.transcriptions))
        if policy.voice_allowed else 0
    )
    return PhotoAssistanceAccess(
        settings_version=settings.version,
        photo_allowed=photos > 0,
        max_photos=photos,
        voice_allowed=policy.voice_allowed,
        max_photos_with_voice=voice_photos,
        remaining_fills=remaining if photos else voice_remaining,
        remaining_voice_fills=voice_remaining,
        resets_at=project.resets_at,
    )


async def ensure_job_owner(
    session: AsyncSession, seller_id: uuid.UUID, trade_point_id: uuid.UUID | None,
    *, for_insert: bool = False,
) -> None:
    """Один допуск к приёму, выполнению и чтению. При повторе перечитать владельца."""
    seller = await session.get(User, seller_id, populate_existing=True)
    if (
        seller is None or seller.role != UserRole.SELLER
        or is_user_blocked(seller) or not seller.is_email_verified
    ):
        raise AssistanceUnavailable()
    # При вставке берём точку до счётчиков и задания. Удаление блокирует её
    # первой и через FK обнуляет ссылку задания. Воркер не берёт обратную блокировку.
    point = await find_seller_trade_point(
        session, seller_id, trade_point_id, with_details=True, for_update=for_insert
    )
    ensure_can_add_products(point)


async def find_job_settings(
    session: AsyncSession, *, voice_available: bool, for_action: bool = False,
) -> AssistanceSettings:
    """На сайте сравниваем и разрешаем только режимы, которые уже умеет воркер.

    Администратор может заранее подготовить и посмотреть полные условия.
    """
    settings = await find_settings(session, for_action=for_action)
    return replace(
        settings,
        policies=tuple(
            replace(
                policy, max_photos=min(MAX_JOB_PHOTOS, policy.max_photos),
                voice_allowed=voice_available and policy.voice_allowed,
                max_photos_with_voice=min(MAX_JOB_PHOTOS, policy.max_photos_with_voice),
            )
            for policy in settings.policies
        ),
    )


async def job_access(
    session: AsyncSession, seller_id: uuid.UUID, settings: AssistanceSettings, now: datetime
) -> PhotoAssistanceAccess:
    """Перечитать текущий тариф и расход для доступных в сборке режимов."""
    tariff = await find_seller_tariff(session, seller_id)
    project = await find_project_usage(session, now)
    seller = await find_seller_usage(session, seller_id, project.period_start)
    return resolve_photo_assistance(tariff, settings, project, seller)


def assistance_form(
    tariff: SellerTariff, settings: AssistanceSettings, project: ProjectUsage, seller: Counter
) -> AssistanceForm | None:
    """Одинаковая модель блока для предпросмотра условий и формы продавца."""
    access = resolve_photo_assistance(tariff, settings, project, seller)
    if not (access.photo_allowed or access.voice_allowed):
        return None

    # Тариф сравнения нужен только для подписи. На допуск к операции он не влияет.
    pro = resolve_photo_assistance(
        SellerTariff(Tariff.PRO, TARIFF_LIMITS[Tariff.PRO]), settings, project, seller
    )
    photos = pro.max_photos if pro.max_photos > access.max_photos else None
    voice = pro.voice_allowed and not access.voice_allowed
    voice_photos = (
        pro.max_photos_with_voice
        if access.voice_allowed and pro.max_photos_with_voice > access.max_photos_with_voice
        else None
    )
    benefits = AssistanceBenefits(photos, voice, voice_photos) if photos or voice or voice_photos else None
    return AssistanceForm(access, benefits, settings.provider)


async def load_assistance_form(
    session: AsyncSession, seller_id: uuid.UUID, tariff: SellerTariff, now: datetime,
    *, available: AvailableModels,
) -> AssistanceForm | None:
    """Подготовить блок после допуска к добавлению товара. Не менять состояние.

    Использовать уже загруженный тариф и общий расчёт прав. Сравнить условия
    без учёта временного расхода, скрыть недоступные преимущества и пустой блок.
    """
    settings = await find_job_settings(session, voice_available=available.voice_available)
    if not settings.enabled:
        return None
    project = await find_project_usage(session, now)
    seller = await find_seller_usage(session, seller_id, project.period_start)
    form = assistance_form(tariff, settings, project, seller)
    if not form:
        return None
    health = await read_health(session)
    photo = select_route(settings, available, health, now, with_voice=False, photos=1)
    voice = select_route(settings, available, health, now, with_voice=True, photos=0)
    return replace(
        form, photo_paused=form.access.photo_allowed and not photo,
        voice_paused=form.access.voice_allowed and not voice,
    )
