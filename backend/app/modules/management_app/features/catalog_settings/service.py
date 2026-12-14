import uuid
from collections.abc import Mapping
from dataclasses import dataclass, field

from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.catalog.domain.product_category import (
    ACTIVITY_THRESHOLD_MAX,
    ACTIVITY_THRESHOLD_MIN,
    CategoryThreshold,
    list_category_thresholds,
    parse_activity_thresholds,
    set_activity_thresholds,
)

# Раздел админа «Каталог»: порог активной точки по направлениям. Правило
# и границы — в catalog, здесь — сценарий админа


@dataclass(frozen=True)
class CatalogSettingsPage:
    thresholds: tuple[CategoryThreshold, ...]
    # Введённое при ошибке: {id категории: строка}. Пусто — значения из базы
    values: Mapping[uuid.UUID, str] = field(default_factory=dict)
    threshold_min: int = ACTIVITY_THRESHOLD_MIN
    threshold_max: int = ACTIVITY_THRESHOLD_MAX


async def load_catalog_settings(session: AsyncSession) -> CatalogSettingsPage:
    return CatalogSettingsPage(thresholds=await list_category_thresholds(session))


async def save_activity_thresholds(
    session: AsyncSession, raw_thresholds: Mapping[uuid.UUID, str]
) -> None:
    names = {category.id: category.name for category in await list_category_thresholds(session)}
    # Поля только известных направлений: подделанное поле просто не читаем
    thresholds = parse_activity_thresholds(
        {category_id: raw_thresholds.get(category_id, "") for category_id in names}, names
    )
    await set_activity_thresholds(session, thresholds)
    await session.commit()
