from sqlalchemy import Select, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.auth.domain.user import User
from app.modules.catalog.domain.allowed_trade_point import (
    allowed_trade_point_condition,
    waiting_for_city_condition,
)
from app.modules.catalog.domain.moderation import ModerationStatus
from app.modules.catalog.domain.product import Product
from app.modules.catalog.domain.storefront import public_trade_point_condition
from app.modules.catalog.domain.trade_point import TradePoint

# Очередь проверки: записи «на проверке», старые первыми — по времени отправки.
# В очередь не попадают записи, которые никто не увидит, пока не уйдёт
# причина: записи недопущенных точек (продавец заблокирован или город
# не подключён), скрытые продавцом товары и товары неодобренной точки
# (сначала решается точка). Причина ушла — запись снова в очереди на своём
# месте. Одно правило для админа и будущей проверки ИИ. Запросы уже
# соединены с продавцом (users), товары — ещё и с точкой: вызывающий может
# добавить их колонки


def trade_points_awaiting_moderation() -> Select[TradePoint]:
    return (
        select(TradePoint)
        .join(User, User.id == TradePoint.seller_id)
        .where(
            TradePoint.moderation_status == ModerationStatus.PENDING,
            allowed_trade_point_condition(),
        )
        .order_by(TradePoint.moderation_requested_at, TradePoint.id)
    )


def products_awaiting_moderation() -> Select[Product]:
    return (
        select(Product)
        .join(TradePoint, TradePoint.id == Product.trade_point_id)
        .join(User, User.id == TradePoint.seller_id)
        .where(
            Product.moderation_status == ModerationStatus.PENDING,
            Product.is_hidden.is_(False),
            public_trade_point_condition(),
        )
        .order_by(Product.moderation_requested_at, Product.id)
    )


# Сколько точек на проверке ждут подключения своего города — для строки
# под очередью: иначе пустая очередь удивляла бы
async def count_trade_points_waiting_for_city(session: AsyncSession) -> int:
    return await session.scalar(
        select(func.count())
        .select_from(TradePoint)
        .where(
            TradePoint.moderation_status == ModerationStatus.PENDING,
            waiting_for_city_condition(),
        )
    ) or 0
