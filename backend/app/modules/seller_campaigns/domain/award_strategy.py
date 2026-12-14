import uuid
from abc import ABC, abstractmethod
from dataclasses import dataclass
from enum import StrEnum

from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.catalog.domain.active_trade_point import active_directions
from app.modules.catalog.domain.product_category import ProductCategory
from app.modules.catalog.domain.trade_point import TradePoint

# Стратегии акции: кому достаётся место. Это точка расширения (OCP):
# раздача мест (features/award_places) знает только базовый класс, а какая
# стратегия работает у акции, выбирает админ из этого списка.
# Новая стратегия — новый класс, значение AwardStrategyKey, строка
# в AWARD_STRATEGIES, название и пояснение в templates/campaign_names.html
# и тест. Раздача, лендинг и кабинет при этом не меняются.
# Удалить стратегию, которую выбрала хоть одна акция, — только вместе
# с миграцией этих акций: в базе хранится ключ


class AwardStrategyKey(StrEnum):
    # Место — точкам, которые набрали порог товаров; раньше тот, кто раньше
    # открыл точку
    FIRST_ACTIVE_TRADE_POINTS = "first_active_trade_points"


# Точка, которая подходит под стратегию. Сколько мест, одно ли место
# на продавца и ИНН — решает раздача, а не стратегия
@dataclass(frozen=True)
class PlaceCandidate:
    seller_id: uuid.UUID
    trade_point_id: uuid.UUID
    # ИНН точки: одно место на ИНН. Пусто только у точек, созданных до этого
    # поля, — им место не даётся
    inn: str | None
    # Направления, по которым точка подходит, в порядке списка категорий:
    # в них раздача ищет строку мест, потом берёт «любое направление»
    category_ids: tuple[uuid.UUID, ...]


class AwardStrategy(ABC):
    # Кто подходит в этом городе, в порядке очереди: первые получают места
    # раньше. Уже получивших место раздача пропустит сама
    @abstractmethod
    async def find_candidates(
        self, session: AsyncSession, city_id: uuid.UUID
    ) -> list[PlaceCandidate]: ...


# Активные точки города (правило catalog): одобрены, допущены и набрали
# порог хотя бы в одном направлении. Раньше — кто раньше открыл точку
class FirstActiveTradePoints(AwardStrategy):
    async def find_candidates(
        self, session: AsyncSession, city_id: uuid.UUID
    ) -> list[PlaceCandidate]:
        rows = await session.execute(
            active_directions()
            .add_columns(TradePoint.seller_id, TradePoint.inn)
            .where(TradePoint.city_id == city_id)
            .order_by(TradePoint.created_at, TradePoint.id, ProductCategory.position)
        )
        candidates: dict[uuid.UUID, PlaceCandidate] = {}
        for trade_point_id, category_id, seller_id, inn in rows:
            known = candidates.get(trade_point_id)
            candidates[trade_point_id] = PlaceCandidate(
                seller_id=seller_id,
                trade_point_id=trade_point_id,
                inn=inn,
                category_ids=(*(known.category_ids if known else ()), category_id),
            )
        return list(candidates.values())


AWARD_STRATEGIES: dict[AwardStrategyKey, AwardStrategy] = {
    AwardStrategyKey.FIRST_ACTIVE_TRADE_POINTS: FirstActiveTradePoints(),
}
