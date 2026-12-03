from sqlalchemy import Select, select

from app.modules.auth.domain.user import User, not_blocked_condition
from app.modules.catalog.domain.moderation import ModerationStatus
from app.modules.catalog.domain.product import Product
from app.modules.catalog.domain.trade_point import TradePoint

# Очередь проверки: записи «на проверке», старые первыми — по времени отправки.
# В очередь не попадают записи, которые никто не увидит, пока не уйдёт
# причина: записи заблокированных продавцов, скрытые продавцом товары
# и товары неодобренной точки (сначала решается точка). Причина ушла —
# запись снова в очереди на своём месте. Одно правило для админа и будущей
# проверки ИИ. Запросы уже соединены с продавцом (users), товары — ещё
# и с точкой: вызывающий может добавить их колонки


def trade_points_awaiting_moderation() -> Select[TradePoint]:
    return (
        select(TradePoint)
        .join(User, User.id == TradePoint.seller_id)
        .where(TradePoint.moderation_status == ModerationStatus.PENDING, not_blocked_condition())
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
            TradePoint.moderation_status == ModerationStatus.APPROVED,
            not_blocked_condition(),
        )
        .order_by(Product.moderation_requested_at, Product.id)
    )
