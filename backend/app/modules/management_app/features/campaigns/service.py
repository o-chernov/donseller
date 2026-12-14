import uuid
from dataclasses import dataclass

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.cities.domain.city import list_cities
from app.modules.seller_campaigns.domain.award_strategy import AwardStrategyKey
from app.modules.seller_campaigns.domain.campaign import (
    BADGE_HINT_MAX_LENGTH,
    BADGE_HINT_MIN_LENGTH,
    EXTRA_BENEFITS_MAX_LENGTH,
    EXTRA_BENEFITS_MAX_LINES,
    PRO_MONTHS_MAX,
    PRO_MONTHS_MIN,
    TITLE_MAX_LENGTH,
    TITLE_MIN_LENGTH,
    CampaignInput,
    add_campaign,
    apply_campaign_fields,
    benefit_lines,
    campaign_input_from,
    find_campaign,
    list_campaigns,
    parse_campaign_input,
)
from app.modules.seller_campaigns.domain.campaign_award import SellerCampaignAward
from app.modules.seller_campaigns.domain.campaign_deletion import (
    CANCELLATION_NOTE_MAX_LENGTH,
    delete_campaign,
)
from app.modules.seller_campaigns.domain.campaign_run import CampaignRunState
from app.modules.seller_campaigns.domain.campaign_summary import find_unfinished_campaigns

# Вкладка «Акции» раздела «Города»: акции для продавцов — создать, изменить,
# удалить. Правила — в модуле seller_campaigns, здесь — сценарий админа


# Акция в городе в карточке акции
@dataclass(frozen=True)
class CampaignCity:
    city_id: uuid.UUID
    city_name: str
    state: CampaignRunState
    taken: int
    total: int


@dataclass(frozen=True)
class CampaignCard:
    id: uuid.UUID
    title: str
    badge_hint: str
    award_strategy: AwardStrategyKey
    pro_months: int
    benefits: tuple[str, ...]
    # Города, где акция подготовлена, идёт или на паузе
    cities: tuple[CampaignCity, ...]


async def list_campaign_cards(session: AsyncSession) -> tuple[CampaignCard, ...]:
    city_names = {city.id: city.name for city in await list_cities(session)}
    cities: dict[uuid.UUID, list[CampaignCity]] = {}
    for summary in await find_unfinished_campaigns(session):
        cities.setdefault(summary.campaign_id, []).append(
            CampaignCity(
                city_id=summary.city_id,
                city_name=city_names.get(summary.city_id, ""),
                state=summary.state,
                taken=summary.taken,
                total=summary.total,
            )
        )
    return tuple(
        CampaignCard(
            id=campaign.id,
            title=campaign.title,
            badge_hint=campaign.badge_hint,
            award_strategy=campaign.award_strategy,
            pro_months=campaign.pro_months,
            benefits=benefit_lines(campaign.extra_benefits),
            cities=tuple(sorted(cities.get(campaign.id, ()), key=lambda city: city.city_name)),
        )
        for campaign in await list_campaigns(session)
    )


# Пределы полей — для атрибутов формы: своих копий чисел у страницы нет
@dataclass(frozen=True)
class CampaignLimits:
    title_min: int = TITLE_MIN_LENGTH
    title_max: int = TITLE_MAX_LENGTH
    badge_hint_min: int = BADGE_HINT_MIN_LENGTH
    badge_hint_max: int = BADGE_HINT_MAX_LENGTH
    extra_benefits_max: int = EXTRA_BENEFITS_MAX_LENGTH
    extra_benefits_max_lines: int = EXTRA_BENEFITS_MAX_LINES
    pro_months_min: int = PRO_MONTHS_MIN
    pro_months_max: int = PRO_MONTHS_MAX
    cancellation_note_max: int = CANCELLATION_NOTE_MAX_LENGTH


@dataclass(frozen=True)
class CampaignForm:
    # None — новая акция
    campaign_id: uuid.UUID | None
    values: CampaignInput
    # Название, как оно сохранено: его вводят для удаления
    saved_title: str
    # Сколько мест выдано во всех городах — для окна удаления
    awards_count: int
    # Стратегии из кода, в порядке значений
    strategies: tuple[AwardStrategyKey, ...] = tuple(AwardStrategyKey)
    limits: CampaignLimits = CampaignLimits()


# Новая акция: Pro на 12 месяцев, как решено для «Среди первых»
def new_campaign_form() -> CampaignForm:
    return CampaignForm(
        campaign_id=None,
        values=CampaignInput(pro_months="12"),
        saved_title="",
        awards_count=0,
    )


async def load_campaign_form(session: AsyncSession, campaign_id: uuid.UUID | None) -> CampaignForm:
    campaign = await find_campaign(session, campaign_id)
    awards_count = await session.scalar(
        select(func.count())
        .select_from(SellerCampaignAward)
        .where(SellerCampaignAward.campaign_id == campaign.id)
    )
    return CampaignForm(
        campaign_id=campaign.id,
        values=campaign_input_from(campaign),
        saved_title=campaign.title,
        awards_count=awards_count or 0,
    )


# Возвращает id новой акции
async def create_campaign(session: AsyncSession, raw: CampaignInput) -> uuid.UUID:
    campaign = add_campaign(session, parse_campaign_input(raw))
    await session.commit()
    return campaign.id


# Правка меняет слова везде, а условия выданных мест — нет: они записаны
# вместе с местом
async def update_campaign(
    session: AsyncSession, campaign_id: uuid.UUID | None, raw: CampaignInput
) -> None:
    fields = parse_campaign_input(raw)
    campaign = await find_campaign(session, campaign_id, for_update=True)
    apply_campaign_fields(campaign, fields)
    await session.commit()


async def delete_seller_campaign(
    session: AsyncSession, campaign_id: uuid.UUID | None, raw_title: str, raw_note: str
) -> None:
    await delete_campaign(session, campaign_id, raw_title, raw_note)
    await session.commit()
