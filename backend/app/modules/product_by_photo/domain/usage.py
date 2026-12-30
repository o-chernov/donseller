"""Заполнения продавца и проекта, технические вызовы и резерв на время задания."""

import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum

from sqlalchemy import ForeignKey, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base
from app.core.local_time import DISPLAY_TIMEZONE, local_day_start_utc


class ProjectDailyUsage(Base):
    """Строка дня для общих счётчиков и первой блокировки при резервировании."""

    __tablename__ = "product_assistance_project_usage"

    period_start: Mapped[datetime] = mapped_column(primary_key=True)
    fills_used: Mapped[int]
    fills_reserved: Mapped[int]
    descriptions_used: Mapped[int]
    descriptions_reserved: Mapped[int]
    transcriptions_used: Mapped[int]
    transcriptions_reserved: Mapped[int]


class SellerDailyUsage(Base):
    """Один расход на все точки продавца. Смена тарифа не открывает новый период."""

    __tablename__ = "product_assistance_seller_usage"

    seller_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    period_start: Mapped[datetime] = mapped_column(primary_key=True)
    used: Mapped[int]
    reserved: Mapped[int]


@dataclass(frozen=True)
class Counter:
    """Уже учтённые единицы и незавершённые резервы одного счётчика."""

    used: int
    reserved: int

    def remaining(self, limit: int) -> int:
        """При снижении предела ниже расхода новые запросы ждут обновления квоты."""
        return max(0, limit - self.used - self.reserved)


@dataclass(frozen=True)
class ProjectUsage:
    """Суточные итоги проекта для расчёта доступа и страницы администратора."""

    period_start: datetime
    resets_at: datetime
    fills: Counter
    descriptions: Counter
    transcriptions: Counter


class PaidStep(StrEnum):
    """Технические вызовы, которые могут быть оплачены даже при потере ответа."""

    TRANSCRIPTION = "transcription"
    DESCRIPTION = "description"


@dataclass(frozen=True)
class UsageReservation:
    """Резерв связан с заданием и днём приёма в UTC, включая переход через полночь."""

    job_id: uuid.UUID
    seller_id: uuid.UUID
    period_start: datetime
    with_voice: bool


def period_start(now: datetime) -> datetime:
    """Календарные сутки текущих городов. Даже после полуночи закрываем исходный период."""
    day = now.astimezone(DISPLAY_TIMEZONE).date()
    return local_day_start_utc(day)


async def find_project_usage(session: AsyncSession, now: datetime) -> ProjectUsage:
    """Прочитать текущий период по local_day_start_utc без обнуления истории."""
    start = period_start(now)
    end = period_start(now + timedelta(days=1))
    row = await session.get(ProjectDailyUsage, start, populate_existing=True)
    if row is None:
        return ProjectUsage(start, end, Counter(0, 0), Counter(0, 0), Counter(0, 0))
    return ProjectUsage(
        start, end,
        Counter(row.fills_used, row.fills_reserved),
        Counter(row.descriptions_used, row.descriptions_reserved),
        Counter(row.transcriptions_used, row.transcriptions_reserved),
    )


async def find_seller_usage(
    session: AsyncSession, seller_id: uuid.UUID, period_start: datetime
) -> Counter:
    """Прочитать общий расход продавца за период независимо от смены тарифа."""
    row = (await session.execute(
        select(SellerDailyUsage.used, SellerDailyUsage.reserved).where(
            SellerDailyUsage.seller_id == seller_id, SellerDailyUsage.period_start == period_start
        )
    )).one_or_none()
    return Counter(row.used, row.reserved) if row else Counter(0, 0)


@dataclass(frozen=True)
class LockedUsage:
    """Счётчики под блокировками в одной транзакции. Не покидают домен."""

    project: ProjectDailyUsage
    seller: SellerDailyUsage

    def has_reservation(self, *, with_voice: bool) -> bool:
        return (
            self.seller.reserved > 0
            and self.project.fills_reserved > 0
            and self.project.descriptions_reserved > 0
            and (not with_voice or self.project.transcriptions_reserved > 0)
        )


async def lock_usage(
    session: AsyncSession, seller_id: uuid.UUID, start: datetime, *, create: bool = False
) -> LockedUsage:
    """Порядок для приёма, воркера и уборки — проект, продавец, затем задание.

    Первые два запроса дня могут создать строку одновременно. После ON CONFLICT
    в любом случае перечитываем счётчики под FOR NO KEY UPDATE.
    """
    if create:
        await session.execute(
            insert(ProjectDailyUsage).values(
                period_start=start, fills_used=0, fills_reserved=0,
                descriptions_used=0, descriptions_reserved=0,
                transcriptions_used=0, transcriptions_reserved=0,
            ).on_conflict_do_nothing()
        )
    project = await session.get_one(
        ProjectDailyUsage, start, with_for_update={"key_share": True}, populate_existing=True
    )
    if create:
        await session.execute(
            insert(SellerDailyUsage).values(
                seller_id=seller_id, period_start=start, used=0, reserved=0
            ).on_conflict_do_nothing()
        )
    seller = await session.get_one(
        SellerDailyUsage, (seller_id, start), with_for_update={"key_share": True},
        populate_existing=True,
    )
    return LockedUsage(project, seller)


def reserve_usage(usage: LockedUsage, *, with_voice: bool) -> None:
    """После проверки остатка под теми же блокировками занять одно описание и заполнение."""
    usage.project.fills_reserved += 1
    usage.project.descriptions_reserved += 1
    if with_voice:
        usage.project.transcriptions_reserved += 1
    usage.seller.reserved += 1


def settle_usage(
    usage: LockedUsage, *, useful_result: bool, description_started: bool,
    with_voice: bool, transcription_started: bool,
) -> None:
    """Закрыть один резерв при переходе из активного состояния в окончательное.

    Начатые технические вызовы учитываются даже при потере ответа. Личное заполнение
    и заполнение проекта расходуются только за полезное предложение.
    """
    if not usage.has_reservation(with_voice=with_voice):
        raise RuntimeError("Отсутствует резерв активного задания")
    usage.project.fills_reserved -= 1
    usage.project.descriptions_reserved -= 1
    if with_voice:
        usage.project.transcriptions_reserved -= 1
        if transcription_started:
            usage.project.transcriptions_used += 1
    usage.seller.reserved -= 1
    if useful_result:
        usage.project.fills_used += 1
        usage.seller.used += 1
    if description_started:
        usage.project.descriptions_used += 1
