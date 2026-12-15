import uuid

from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.catalog.domain.trade_point import find_seller_trade_point


async def set_storefront_cover(
    session: AsyncSession, seller_id: uuid.UUID, trade_point_id: uuid.UUID | None, enabled: bool
) -> None:
    """Проверить владельца через find_seller_trade_point с блокировкой или TradePointNotFound.

    Установить явное предпочтение обложки и завершить транзакцию. Старым
    точкам без значения доступна автоматическая обложка. Повтор идемпотентен.
    Галерею, статус проверки точки и настройки афиши не менять.
    """
    point = await find_seller_trade_point(session, seller_id, trade_point_id, for_update=True)
    point.cover_enabled = enabled
    await session.commit()
