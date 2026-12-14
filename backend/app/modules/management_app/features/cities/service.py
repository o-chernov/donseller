import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime

from sqlalchemy import distinct, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.auth.domain.user import User, not_blocked_condition
from app.modules.catalog.domain.active_trade_point import active_directions
from app.modules.catalog.domain.allowed_trade_point import allowed_trade_point_condition
from app.modules.catalog.domain.moderation import ModerationStatus
from app.modules.catalog.domain.product_category import (
    CategoryOption,
    ProductCategory,
    list_category_options,
)
from app.modules.catalog.domain.trade_point import TradePoint, trade_point_categories
from app.modules.cities.domain.city import (
    CityStage,
    find_city,
    is_city_connected,
    list_cities,
    parse_stage,
    set_stage,
)
from app.modules.cities.domain.city_details import (
    CityDetailsInput,
    apply_city_details,
    city_details_input_from,
    parse_city_details,
)
from app.modules.seller_campaigns.domain.award_planning import find_planned_awards
from app.modules.seller_campaigns.domain.campaign import SellerCampaign, list_campaigns
from app.modules.seller_campaigns.domain.campaign_award import (
    SellerCampaignAward,
    count_taken_places,
)
from app.modules.seller_campaigns.domain.campaign_run import (
    PAUSE_NOTE_MAX_LENGTH,
    PLACES_COUNT_MAX,
    SellerCampaignPlaces,
    SellerCampaignRun,
    change_pause_note,
    connect_run,
    continue_run,
    find_city_run,
    finish_run,
    parse_pause_note,
    parse_places,
    pause_run,
    remove_prepared_run,
    run_details,
    set_places,
    start_run,
)
from app.modules.seller_campaigns.domain.campaign_summary import (
    CampaignSummary,
    find_city_campaigns,
    find_unfinished_campaigns,
)
from app.modules.seller_campaigns.domain.errors import CampaignRequired, CampaignRunNotFound

# Раздел админа «Города»: где работает Donseller, этап, дата и ссылки,
# акции для продавцов в городе. Правила — в модулях cities, catalog
# и seller_campaigns; здесь — сценарий админа. Наружу — неизменяемые
# объекты страницы, сущности из базы из сервиса не выходят


# Город в списке
@dataclass(frozen=True)
class CityRow:
    id: uuid.UUID
    name: str
    stage: CityStage
    is_connected: bool
    opening_date: date | None
    # Точки продавцов, которые не заблокированы. В неподключённом городе —
    # это те, что ждут
    points_count: int
    active_count: int
    # Незавершённые акции
    campaigns: tuple[CampaignSummary, ...]


async def _points_by_city(session: AsyncSession) -> dict[uuid.UUID, int]:
    rows = await session.execute(
        select(TradePoint.city_id, func.count())
        .join(User, User.id == TradePoint.seller_id)
        .where(not_blocked_condition())
        .group_by(TradePoint.city_id)
    )
    return {city_id: count for city_id, count in rows}


async def _active_by_city(session: AsyncSession) -> dict[uuid.UUID, int]:
    active = active_directions().add_columns(TradePoint.city_id.label("city_id")).subquery()
    rows = await session.execute(
        select(active.c.city_id, func.count(distinct(active.c.trade_point_id))).group_by(
            active.c.city_id
        )
    )
    return {city_id: count for city_id, count in rows}


# Подключённые сверху, за ними те, где ждут точки (больше — выше), потом
# остальные; внутри — по алфавиту
async def list_city_rows(session: AsyncSession) -> tuple[CityRow, ...]:
    cities = await list_cities(session)
    points = await _points_by_city(session)
    active = await _active_by_city(session)
    campaigns: dict[uuid.UUID, list[CampaignSummary]] = {}
    for summary in await find_unfinished_campaigns(session):
        campaigns.setdefault(summary.city_id, []).append(summary)
    rows = [
        CityRow(
            id=city.id,
            name=city.name,
            stage=city.stage,
            is_connected=is_city_connected(city),
            opening_date=city.opening_date,
            points_count=points.get(city.id, 0),
            active_count=active.get(city.id, 0),
            campaigns=tuple(campaigns.get(city.id, ())),
        )
        for city in cities
    ]
    return tuple(
        sorted(rows, key=lambda row: (not row.is_connected, -row.points_count, row.name))
    )


# Кто получил место — строка списка на странице города
@dataclass(frozen=True)
class AwardRow:
    campaign_title: str
    # Точку удалили — место осталось за продавцом
    trade_point_name: str | None
    seller_email: str
    # Строка мест: направление; None — «любое направление»
    places_name: str | None
    awarded_at: datetime


# Сколько точек в направлении: одобренных и активных из них
@dataclass(frozen=True)
class DirectionStats:
    category_name: str
    approved_count: int
    active_count: int


@dataclass(frozen=True)
class CampaignOption:
    id: uuid.UUID
    title: str


@dataclass(frozen=True)
class CityPage:
    id: uuid.UUID
    name: str
    prepositional_name: str
    slug: str
    stage: CityStage
    is_connected: bool
    points_count: int
    details: CityDetailsInput
    campaigns: tuple[CampaignSummary, ...]
    # Сколько точек получат место сразу после «Начать раздачу»: {id акции в городе: число}
    planned_awards: Mapping[uuid.UUID, int]
    # Акции, которых в городе ещё нет
    available_campaigns: tuple[CampaignOption, ...]
    categories: tuple[CategoryOption, ...]
    awards: tuple[AwardRow, ...]
    directions: tuple[DirectionStats, ...]
    places_count_max: int = PLACES_COUNT_MAX
    pause_note_max_length: int = PAUSE_NOTE_MAX_LENGTH


async def _city_awards(session: AsyncSession, city_id: uuid.UUID) -> tuple[AwardRow, ...]:
    rows = await session.execute(
        select(
            SellerCampaign.title,
            TradePoint.name,
            User.email,
            ProductCategory.name,
            SellerCampaignAward.awarded_at,
        )
        .select_from(SellerCampaignAward)
        .join(SellerCampaign, SellerCampaign.id == SellerCampaignAward.campaign_id)
        .join(SellerCampaignPlaces, SellerCampaignPlaces.id == SellerCampaignAward.places_id)
        .join(SellerCampaignRun, SellerCampaignRun.id == SellerCampaignPlaces.run_id)
        .join(User, User.id == SellerCampaignAward.seller_id)
        .outerjoin(TradePoint, TradePoint.id == SellerCampaignAward.trade_point_id)
        .outerjoin(ProductCategory, ProductCategory.id == SellerCampaignPlaces.category_id)
        .where(SellerCampaignRun.city_id == city_id)
        .order_by(SellerCampaignAward.awarded_at.desc(), SellerCampaignAward.id)
    )
    return tuple(
        AwardRow(
            campaign_title=title,
            trade_point_name=trade_point_name,
            seller_email=email,
            places_name=category_name,
            awarded_at=awarded_at,
        )
        for title, trade_point_name, email, category_name, awarded_at in rows
    )


# Одобренные и допущенные точки по направлениям и активные из них
async def _direction_stats(session: AsyncSession, city_id: uuid.UUID) -> tuple[DirectionStats, ...]:
    approved = await session.execute(
        select(ProductCategory.id, ProductCategory.name, func.count())
        .select_from(TradePoint)
        .join(trade_point_categories, trade_point_categories.c.trade_point_id == TradePoint.id)
        .join(ProductCategory, ProductCategory.id == trade_point_categories.c.category_id)
        .where(
            TradePoint.city_id == city_id,
            TradePoint.moderation_status == ModerationStatus.APPROVED,
            allowed_trade_point_condition(),
        )
        .group_by(ProductCategory.id)
        .order_by(ProductCategory.position)
    )
    approved_rows = approved.all()
    active = active_directions().where(TradePoint.city_id == city_id).subquery()
    active_counts = {
        category_id: count
        for category_id, count in await session.execute(
            select(active.c.category_id, func.count()).group_by(active.c.category_id)
        )
    }
    return tuple(
        DirectionStats(
            category_name=name,
            approved_count=approved_count,
            active_count=active_counts.get(category_id, 0),
        )
        for category_id, name, approved_count in approved_rows
    )


async def _planned_awards(
    session: AsyncSession, city_id: uuid.UUID
) -> dict[uuid.UUID, int]:
    runs = await session.scalars(
        select(SellerCampaignRun)
        .where(
            SellerCampaignRun.city_id == city_id,
            SellerCampaignRun.started_at.is_(None),
        )
        .options(*run_details())
    )
    return {run.id: len(await find_planned_awards(session, run)) for run in list(runs)}


async def load_city_page(session: AsyncSession, city_id: uuid.UUID | None) -> CityPage:
    city = await find_city(session, city_id)
    campaigns = await find_city_campaigns(session, city.id)
    in_city = {summary.campaign_id for summary in campaigns}
    points = await _points_by_city(session)
    return CityPage(
        id=city.id,
        name=city.name,
        prepositional_name=city.prepositional_name,
        slug=city.slug,
        stage=city.stage,
        is_connected=is_city_connected(city),
        points_count=points.get(city.id, 0),
        details=city_details_input_from(city),
        campaigns=campaigns,
        planned_awards=await _planned_awards(session, city.id),
        available_campaigns=tuple(
            CampaignOption(id=campaign.id, title=campaign.title)
            for campaign in await list_campaigns(session)
            if campaign.id not in in_city
        ),
        categories=await list_category_options(session),
        awards=await _city_awards(session, city.id),
        directions=await _direction_stats(session, city.id),
    )


# Действия админа. Строка города блокируется (FOR NO KEY UPDATE): две правки
# одного города идут по очереди, а точки с этим городом сохраняются как
# обычно. Действия с акцией блокируют её строку — как раздача мест


async def change_city_stage(session: AsyncSession, city_id: uuid.UUID | None, raw_stage: str) -> None:
    stage = parse_stage(raw_stage)
    city = await find_city(session, city_id, for_update=True)
    set_stage(city, stage)
    await session.commit()


async def save_city_details(
    session: AsyncSession, city_id: uuid.UUID | None, raw: CityDetailsInput
) -> None:
    details = parse_city_details(raw)
    city = await find_city(session, city_id, for_update=True)
    apply_city_details(city, details)
    await session.commit()


async def _category_names(session: AsyncSession) -> dict[uuid.UUID, str]:
    return {category.id: category.name for category in await list_category_options(session)}


async def connect_campaign(
    session: AsyncSession,
    city_id: uuid.UUID | None,
    campaign_id: uuid.UUID | None,
    raw_places: Mapping[uuid.UUID | None, str],
) -> None:
    if campaign_id is None:
        raise CampaignRequired()
    places = parse_places(raw_places)
    city = await find_city(session, city_id, for_update=True)
    await connect_run(session, campaign_id, city, places, await _category_names(session))
    await session.commit()


async def save_run_places(
    session: AsyncSession,
    city_id: uuid.UUID | None,
    run_id: uuid.UUID | None,
    raw_places: Mapping[uuid.UUID | None, str],
) -> None:
    places = parse_places(raw_places)
    city = await find_city(session, city_id)
    run = await find_city_run(session, city.id, run_id, for_update=True)
    taken = await count_taken_places(session, [line.id for line in run.places])
    set_places(run, places, taken, await _category_names(session))
    await session.commit()


async def start_campaign(
    session: AsyncSession, city_id: uuid.UUID | None, run_id: uuid.UUID | None, now: datetime
) -> None:
    city = await find_city(session, city_id)
    run = await find_city_run(session, city.id, run_id, for_update=True)
    start_run(run, city, now)
    await session.commit()


async def pause_campaign(
    session: AsyncSession,
    city_id: uuid.UUID | None,
    run_id: uuid.UUID | None,
    raw_note: str,
    now: datetime,
) -> None:
    note = parse_pause_note(raw_note)
    city = await find_city(session, city_id)
    run = await find_city_run(session, city.id, run_id, for_update=True)
    pause_run(run, note, now)
    await session.commit()


async def change_campaign_pause_note(
    session: AsyncSession, city_id: uuid.UUID | None, run_id: uuid.UUID | None, raw_note: str
) -> None:
    note = parse_pause_note(raw_note)
    city = await find_city(session, city_id)
    run = await find_city_run(session, city.id, run_id, for_update=True)
    change_pause_note(run, note)
    await session.commit()


async def continue_campaign(
    session: AsyncSession, city_id: uuid.UUID | None, run_id: uuid.UUID | None
) -> None:
    city = await find_city(session, city_id)
    run = await find_city_run(session, city.id, run_id, for_update=True)
    continue_run(run)
    await session.commit()


async def finish_campaign(
    session: AsyncSession, city_id: uuid.UUID | None, run_id: uuid.UUID | None, now: datetime
) -> None:
    city = await find_city(session, city_id)
    run = await find_city_run(session, city.id, run_id, for_update=True)
    finish_run(run, now)
    await session.commit()


# Повтор (двойное нажатие) ничего не делает: акции в городе уже нет
async def remove_campaign_from_city(
    session: AsyncSession, city_id: uuid.UUID | None, run_id: uuid.UUID | None
) -> None:
    city = await find_city(session, city_id)
    try:
        run = await find_city_run(session, city.id, run_id, for_update=True)
    except CampaignRunNotFound:
        return
    await remove_prepared_run(session, run)
    await session.commit()
