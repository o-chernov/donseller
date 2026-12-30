"""Правила общего доступа к точке и её ассортименту. Транзакцией владеет сервис."""

import uuid
from dataclasses import dataclass
from datetime import datetime, time

from sqlalchemy import ColumnElement, and_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import joinedload

from app.core.local_time import DISPLAY_TIMEZONE
from app.modules.catalog.domain.allowed_trade_point import allowed_trade_point_condition
from app.modules.catalog.domain.errors import TradePointNotFound
from app.modules.catalog.domain.moderation import ModerationStatus
from app.modules.catalog.domain.opening_hours import (
    WEEKDAYS,
    TimeInterval,
    Weekday,
    WeeklyHours,
)
from app.modules.catalog.domain.product import Availability, Product
from app.modules.catalog.domain.product_photo import ProductPhoto
from app.modules.catalog.domain.trade_point import TradePoint
from app.modules.catalog.domain.trade_point_photo import TradePointPhoto
from app.modules.catalog.domain.trade_point_slug import (
    is_reserved_slug,
    is_slug_format_valid,
)
from app.modules.photos.domain.photo import Photo, unavailable_photo_condition


def public_slug(raw_slug: str) -> str:
    """Разрешён только сегмент пути, без пробелов и адреса сайта."""
    slug = raw_slug.lower()
    if not raw_slug.isascii() or not is_slug_format_valid(slug) or is_reserved_slug(slug):
        raise TradePointNotFound()
    return slug


def public_trade_point_condition() -> ColumnElement[bool]:
    """Допуск allowed_trade_point_condition() и одобрение текущей версии точки.

    Условие для TradePoint в публичной выборке, active_directions и очереди
    товаров. Порог, тариф, ассортимент и участие в акциях здесь не проверяются.
    Очередь самих точек по-прежнему проверяет только допуск и ожидание решения.
    """
    return and_(
        TradePoint.moderation_status == ModerationStatus.APPROVED,
        allowed_trade_point_condition(),
        ~select(Photo.id)
        .where(Photo.id == TradePoint.avatar_photo_id, unavailable_photo_condition())
        .correlate(TradePoint).exists(),
        ~select(TradePointPhoto.photo_id)
        .join(Photo, Photo.id == TradePointPhoto.photo_id)
        .where(TradePointPhoto.trade_point_id == TradePoint.id, unavailable_photo_condition())
        .correlate(TradePoint).exists(),
    )


def visible_product_condition() -> ColumnElement[bool]:
    """Условие для Product без учёта точки и наличия.

    Здесь проверяются одобрение, отсутствие скрытия и EXISTS фото для
    counted_product_condition(). Подсчёт порога вызывает это правило отдельно.
    """
    return and_(
        Product.moderation_status == ModerationStatus.APPROVED,
        Product.is_hidden.is_(False),
        ~select(ProductPhoto.photo_id)
        .join(Photo, Photo.id == ProductPhoto.photo_id)
        .where(ProductPhoto.product_id == Product.id, unavailable_photo_condition())
        .correlate(Product).exists(),
        select(ProductPhoto.photo_id)
        .where(ProductPhoto.product_id == Product.id)
        .correlate(Product)
        .exists(),
    )


def main_product_photo_id() -> ColumnElement[uuid.UUID]:
    """Главное фото по порядку продавца, в том числе у старых записей с пропуском позиции."""
    return (
        select(ProductPhoto.photo_id)
        .where(ProductPhoto.product_id == Product.id)
        .order_by(ProductPhoto.position, ProductPhoto.photo_id)
        .limit(1)
        .correlate(Product)
        .scalar_subquery()
    )


def in_stock_condition() -> ColumnElement[bool]:
    return Product.availability == Availability.IN_STOCK


def storefront_product_condition(trade_point_id: uuid.UUID) -> ColumnElement[bool]:
    """Ограничить Product данной публичной точкой и visible_product_condition().

    Использовать для списка, категорий, карточки, цели афиши и раскрытия
    телефона товара. Для афиши отдельно требуется товар в наличии.
    """
    return and_(
        Product.trade_point_id == trade_point_id,
        visible_product_condition(),
        select(TradePoint.id)
        .where(TradePoint.id == Product.trade_point_id, public_trade_point_condition())
        .correlate(Product)
        .exists(),
    )


async def find_public_trade_point(
    session: AsyncSession, raw_slug: str, *, with_details: bool = False
) -> TradePoint:
    """Найти доступную точку по одному сегменту пути или поднять TradePointNotFound.

    До SQL проверить формат и резерв имён из trade_point_slug, не извлекать
    последний сегмент из полного URL формы. У карточки товара нет галереи точки.
    На витрине статус и фотографии читаем одним SELECT. Иначе после проверки
    одобрения второй SELECT может взять новые фото с ещё не проверенной правки.
    """
    slug = public_slug(raw_slug)
    statement = (
        select(TradePoint)
        .where(TradePoint.slug == slug, public_trade_point_condition())
        .options(joinedload(TradePoint.city, innerjoin=True), joinedload(TradePoint.avatar))
    )
    if with_details:
        statement = statement.options(
            joinedload(TradePoint.photo_links).joinedload(TradePointPhoto.photo, innerjoin=True)
        )
    point = (await session.execute(statement)).unique().scalar_one_or_none()
    if point is None:
        raise TradePointNotFound()
    return point


@dataclass(frozen=True)
class HoursToday:
    """Текущий день и интервал работы. При выходном интервала нет."""

    weekday: Weekday
    current_interval: TimeInterval | None


def hours_today(hours: WeeklyHours, now: datetime) -> HoursToday | None:
    """По одному моменту UTC определить день и открытый интервал в местном времени.

    Вернуть None, если у недели нет расписания. Начало включено, конец исключён.
    Закрытие в 00:00 означает конец дня, 00:00–00:00 означает весь день.
    """
    if not hours.has_working_day():
        return None
    local = now.astimezone(DISPLAY_TIMEZONE)
    day = WEEKDAYS[local.weekday()]
    for interval in hours.for_weekday(day):
        if interval.opens <= local.time() and (
            interval.closes == time.min or local.time() < interval.closes
        ):
            return HoursToday(day, interval)
    return HoursToday(day, None)
