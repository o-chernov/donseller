from dataclasses import dataclass
from datetime import date

from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.catalog.domain.product_category import list_category_thresholds
from app.modules.cities.domain.city import find_city_by_slug, is_city_connected
from app.modules.cities.domain.errors import CityNotFound
from app.modules.seller_campaigns.domain.campaign_run import CampaignRunState
from app.modules.seller_campaigns.domain.campaign_summary import (
    CampaignSummary,
    find_city_campaigns,
    find_public_campaigns,
)

# Лендинг города donseller.ru/<адрес>: что такое Donseller, дата открытия,
# акции для продавцов. Открыт всем, когда город подключён; до этого его видит
# только админ — посмотреть, как он будет выглядеть. Наружу — неизменяемый
# объект страницы


@dataclass(frozen=True)
class CityLanding:
    name: str
    slug: str
    prepositional_name: str
    # Город подключён — лендинг видят все. Нет — только админ
    is_public: bool
    # Дата открытия, только если она ещё впереди: прошедшую не показываем
    opening_date: date | None
    vk_url: str | None
    max_url: str | None
    # Идущие и на паузе — их видят все
    campaigns: tuple[CampaignSummary, ...]
    # Подготовленные — только админу, с пометкой
    prepared_campaigns: tuple[CampaignSummary, ...]
    # Порог активной точки: одинаковый у всех направлений или «от и до»
    min_threshold: int
    max_threshold: int


# Лендинг по адресу. Только отсутствие города разрешает поиск точки.
# today — сегодняшняя дата по Москве: прошедшую дату открытия не показываем
async def load_city_landing(
    session: AsyncSession, raw_slug: str, today: date, *, viewer_is_admin: bool
) -> CityLanding | None:
    if not raw_slug.isascii():
        raise CityNotFound()
    city = await find_city_by_slug(session, raw_slug)
    if city is None:
        return None
    is_public = is_city_connected(city)
    if not is_public and not viewer_is_admin:
        raise CityNotFound()
    prepared: tuple[CampaignSummary, ...] = ()
    if viewer_is_admin:
        prepared = tuple(
            summary
            for summary in await find_city_campaigns(session, city.id)
            if summary.state == CampaignRunState.PREPARED
        )
    thresholds = [category.activity_threshold for category in await list_category_thresholds(session)]
    return CityLanding(
        name=city.name,
        slug=city.slug,
        prepositional_name=city.prepositional_name,
        is_public=is_public,
        opening_date=(
            city.opening_date if city.opening_date is not None and city.opening_date >= today else None
        ),
        vk_url=city.vk_url,
        max_url=city.max_url,
        campaigns=await find_public_campaigns(session, city.id),
        prepared_campaigns=prepared,
        min_threshold=min(thresholds, default=0),
        max_threshold=max(thresholds, default=0),
    )
