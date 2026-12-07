import uuid
from dataclasses import dataclass
from enum import StrEnum

from sqlalchemy.ext.asyncio import AsyncSession

# Тарифы продавца и что они дают. Платных тарифов пока нет — у всех
# бесплатный. Когда появится оплата, меняется только этот модуль: новый тариф —
# строка в TARIFF_LIMITS, а find_seller_tariff начнёт читать подписку продавца.
# Сценарии, которые сверяются с пределами, от этого не меняются


class Tariff(StrEnum):
    FREE = "free"


# Пределы тарифа. Новый предел (например, число товаров) — новое поле
@dataclass(frozen=True)
class TariffLimits:
    # Сколько торговых точек можно открыть
    max_trade_points: int
    # Сколько фото можно поставить одному товару и одной точке
    max_product_photos: int
    max_trade_point_photos: int


TARIFF_LIMITS: dict[Tariff, TariffLimits] = {
    Tariff.FREE: TariffLimits(
        max_trade_points=1, max_product_photos=5, max_trade_point_photos=5
    ),
}


@dataclass(frozen=True)
class SellerTariff:
    tariff: Tariff
    limits: TariffLimits


# Действующий тариф продавца. Сессия базы и id продавца уже в подписи:
# когда функция начнёт читать подписку, вызывающий код не изменится
async def find_seller_tariff(session: AsyncSession, seller_id: uuid.UUID) -> SellerTariff:
    return SellerTariff(Tariff.FREE, TARIFF_LIMITS[Tariff.FREE])
