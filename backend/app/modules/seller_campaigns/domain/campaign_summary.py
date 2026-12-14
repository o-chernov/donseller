import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.catalog.domain.product_category import list_category_options
from app.modules.cities.domain.city import City
from app.modules.seller_campaigns.domain.award_strategy import AwardStrategyKey
from app.modules.seller_campaigns.domain.campaign import SellerCampaign, benefit_lines
from app.modules.seller_campaigns.domain.campaign_award import SellerCampaignAward, count_taken_places
from app.modules.seller_campaigns.domain.campaign_run import (
    CampaignRunState,
    SellerCampaignPlaces,
    SellerCampaignRun,
    ordered_places,
    public_condition,
    run_details,
    run_state,
)

# Акция в городе для показа: лендинг, кабинет продавца, админка. Наружу —
# неизменяемые объекты, сущности из базы не выходят


# Город из выданного места задаёт начало льготы и после переезда точки.
@dataclass(frozen=True)
class SellerAward:
    campaign_id: uuid.UUID
    title: str
    badge_hint: str
    city_prepositional_name: str
    pro_months: int
    benefits: tuple[str, ...]
    awarded_at: datetime


async def find_seller_awards(
    session: AsyncSession, seller_id: uuid.UUID
) -> tuple[SellerAward, ...]:
    rows = await session.execute(
        select(SellerCampaignAward, SellerCampaign.title, SellerCampaign.badge_hint, City.prepositional_name)
        .join(SellerCampaign, SellerCampaign.id == SellerCampaignAward.campaign_id)
        .join(SellerCampaignPlaces, SellerCampaignPlaces.id == SellerCampaignAward.places_id)
        .join(SellerCampaignRun, SellerCampaignRun.id == SellerCampaignPlaces.run_id)
        .join(City, City.id == SellerCampaignRun.city_id)
        .where(SellerCampaignAward.seller_id == seller_id)
        .order_by(SellerCampaignAward.awarded_at, SellerCampaignAward.id)
    )
    return tuple(
        SellerAward(
            campaign_id=award.campaign_id,
            title=title,
            badge_hint=badge_hint,
            city_prepositional_name=city_name,
            pro_months=award.pro_months,
            benefits=benefit_lines(award.extra_benefits),
            awarded_at=award.awarded_at,
        )
        for award, title, badge_hint, city_name in rows
    )


@dataclass(frozen=True)
class PlacesLine:
    places_id: uuid.UUID
    # None — «любое направление»
    category_id: uuid.UUID | None
    category_name: str | None
    total: int
    taken: int

    @property
    def left(self) -> int:
        return max(self.total - self.taken, 0)


@dataclass(frozen=True)
class CampaignSummary:
    run_id: uuid.UUID
    campaign_id: uuid.UUID
    city_id: uuid.UUID
    title: str
    badge_hint: str
    award_strategy: AwardStrategyKey
    pro_months: int
    benefits: tuple[str, ...]
    state: CampaignRunState
    pause_note: str | None
    started_at: datetime | None
    finished_at: datetime | None
    # Направления по порядку, «любое направление» — последней
    lines: tuple[PlacesLine, ...]

    @property
    def total(self) -> int:
        return sum(line.total for line in self.lines)

    @property
    def taken(self) -> int:
        return sum(line.taken for line in self.lines)

    @property
    def left(self) -> int:
        return sum(line.left for line in self.lines)

    # Места поделены по направлениям — тогда показываем остаток по каждому:
    # общий счёт обманул бы продавца, в чьём направлении мест нет
    @property
    def is_split_by_direction(self) -> bool:
        return any(line.category_id is not None for line in self.lines)

    # Строки, которые подходят точке с этими направлениями: её направления
    # и «любое»
    def lines_for(self, category_ids: Sequence[uuid.UUID]) -> tuple[PlacesLine, ...]:
        return tuple(
            line
            for line in self.lines
            if line.category_id is None or line.category_id in category_ids
        )


# Акции в городе для показа. Строки мест и акции должны быть загружены
# (run_details)
async def summarize_runs(
    session: AsyncSession, runs: Sequence[SellerCampaignRun]
) -> list[CampaignSummary]:
    if not runs:
        return []
    categories = await list_category_options(session)
    category_names = {category.id: category.name for category in categories}
    category_positions = {category.id: position for position, category in enumerate(categories)}
    taken = await count_taken_places(
        session, [line.id for run in runs for line in run.places]
    )
    return [
        CampaignSummary(
            run_id=run.id,
            campaign_id=run.campaign_id,
            city_id=run.city_id,
            title=run.campaign.title,
            badge_hint=run.campaign.badge_hint,
            award_strategy=run.campaign.award_strategy,
            pro_months=run.campaign.pro_months,
            benefits=benefit_lines(run.campaign.extra_benefits),
            state=run_state(run),
            pause_note=run.pause_note,
            started_at=run.started_at,
            finished_at=run.finished_at,
            lines=tuple(
                PlacesLine(
                    places_id=line.id,
                    category_id=line.category_id,
                    category_name=category_names.get(line.category_id) if line.category_id else None,
                    total=line.places_count,
                    taken=taken.get(line.id, 0),
                )
                for line in ordered_places(run.places, category_positions)
            ),
        )
        for run in runs
    ]


# Акции, которые видят продавцы и покупатели: идут или на паузе, по времени
# начала
async def find_public_campaigns(
    session: AsyncSession, city_id: uuid.UUID
) -> tuple[CampaignSummary, ...]:
    runs = list(
        await session.scalars(
            select(SellerCampaignRun)
            .where(SellerCampaignRun.city_id == city_id, public_condition())
            .options(*run_details())
            .order_by(SellerCampaignRun.started_at, SellerCampaignRun.id)
        )
    )
    return tuple(await summarize_runs(session, runs))


# Все акции города для админа: незавершённые сверху, по времени подключения
async def find_city_campaigns(
    session: AsyncSession, city_id: uuid.UUID
) -> tuple[CampaignSummary, ...]:
    runs = list(
        await session.scalars(
            select(SellerCampaignRun)
            .where(SellerCampaignRun.city_id == city_id)
            .options(*run_details())
            .order_by(
                SellerCampaignRun.finished_at.is_not(None),
                SellerCampaignRun.created_at,
                SellerCampaignRun.id,
            )
        )
    )
    return tuple(await summarize_runs(session, runs))


# Незавершённые акции во всех городах — для списка городов и списка акций
async def find_unfinished_campaigns(
    session: AsyncSession,
) -> list[CampaignSummary]:
    runs = list(
        await session.scalars(
            select(SellerCampaignRun)
            .where(SellerCampaignRun.finished_at.is_(None))
            .options(*run_details())
            .order_by(SellerCampaignRun.created_at, SellerCampaignRun.id)
        )
    )
    return await summarize_runs(session, runs)
