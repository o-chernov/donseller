import uuid
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.catalog.domain.errors import TradePointNotFound
from app.modules.catalog.domain.storefront import public_trade_point_condition
from app.modules.catalog.domain.trade_point import TradePoint


@dataclass(frozen=True)
class StorefrontSign:
    """Минимальные данные печати. Адрес вычислит веб-вход по текущему slug."""

    name: str
    slug: str


async def load_storefront_sign(
    session: AsyncSession, seller_id: uuid.UUID, trade_point_id: uuid.UUID | None
) -> StorefrontSign:
    """При каждом скачивании проверить владельца и public_trade_point_condition.

    Недоступная или чужая точка даёт TradePointNotFound. Вернуть название и slug
    только после commit, чтобы генерация файла не занимала подключение к БД.
    """
    row = (
        await session.execute(
            select(TradePoint.name, TradePoint.slug).where(
                TradePoint.seller_id == seller_id,
                TradePoint.id == trade_point_id,
                public_trade_point_condition(),
            )
        )
    ).one_or_none()
    if row is None:
        raise TradePointNotFound()
    await session.commit()
    return StorefrontSign(*row)
