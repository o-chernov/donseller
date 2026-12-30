"""Данные для разных способов показа одной точки. Фотографии передаются через PhotoView."""

import uuid
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal

from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.catalog.domain.legal_status import LegalStatus
from app.modules.catalog.domain.opening_hours import WeeklyHours
from app.modules.catalog.domain.product import Availability, PriceUnit, Product
from app.modules.catalog.domain.storefront import HoursToday, hours_today
from app.modules.catalog.domain.trade_point import (
    PaymentMethod,
    TradePoint,
    TradePointKind,
)
from app.modules.catalog.domain.trade_point_phone import confirmed_phone_revision
from app.modules.photos.domain.photo import PhotoView, photo_view
from app.modules.seller_campaigns.domain.campaign_summary import find_seller_awards


@dataclass(frozen=True)
class StorefrontBadge:
    """Из награды продавца доступны только подписи значка."""

    title: str
    hint: str


@dataclass(frozen=True)
class StorefrontIdentity:
    """Общая часть витрины и карточки товара. Номер здесь недопустим."""

    id: uuid.UUID
    slug: str
    name: str
    city_name: str
    address: str | None
    avatar: PhotoView | None
    today: HoursToday | None
    badges: tuple[StorefrontBadge, ...]
    # None исключает кнопку. Нужна только для привязки действия к версии контакта.
    phone_revision: uuid.UUID | None


@dataclass(frozen=True)
class StorefrontDetails:
    """«О магазине». Статус и ИНН выводятся только в сведениях о продавце."""

    kind: TradePointKind
    description: str | None
    photos: tuple[PhotoView, ...]
    location_details: str | None
    hours: WeeklyHours
    hours_note: str | None
    payment_methods: tuple[PaymentMethod, ...]
    legal_status: LegalStatus | None
    inn: str | None = field(repr=False)


@dataclass(frozen=True)
class ProductTile:
    id: uuid.UUID
    name: str
    main_photo: PhotoView
    price: Decimal
    price_unit: PriceUnit
    availability: Availability


async def load_public_identity(
    session: AsyncSession, point: TradePoint, now: datetime
) -> StorefrontIdentity:
    """Общая шапка публичной точки и товара после проверки find_public_trade_point.

    Собрать часы через hours_today, версию кнопки через confirmed_phone_revision.
    Из find_seller_awards оставить только title и badge_hint. Не запрашивать
    статистику кабинета или номер. Без commit.
    """
    return await load_storefront_identity(
        session, point, now, await confirmed_phone_revision(session, point.id), public_photos=True
    )


async def load_storefront_identity(
    session: AsyncSession, point: TradePoint, now: datetime, phone_revision: uuid.UUID | None,
    *, public_photos: bool = False,
) -> StorefrontIdentity:
    """Для предпросмотра контакт не запрашиваем. Данные точки загружены явно."""
    awards = await find_seller_awards(session, point.seller_id)
    return StorefrontIdentity(
        id=point.id,
        slug=point.slug,
        name=point.name,
        city_name=point.city.name,
        address=point.address,
        avatar=(
            photo_view(point.avatar, public=public_photos)
            if point.avatar and point.avatar.withdrawn_at is None else None
        ),
        today=hours_today(WeeklyHours.from_json(point.opening_hours), now),
        badges=tuple(StorefrontBadge(award.title, award.badge_hint) for award in awards),
        phone_revision=phone_revision,
    )


def storefront_details(point: TradePoint, *, public_photos: bool = False) -> StorefrontDetails:
    return StorefrontDetails(
        kind=point.kind,
        description=point.description,
        photos=tuple(
            photo_view(link.photo, public=public_photos)
            for link in point.photo_links if link.photo.withdrawn_at is None
        ),
        location_details=point.location_details,
        hours=WeeklyHours.from_json(point.opening_hours),
        hours_note=point.opening_hours_note,
        payment_methods=tuple(PaymentMethod(value) for value in point.payment_methods),
        legal_status=point.legal_status,
        inn=point.inn,
    )


def storefront_cover(point: TradePoint, details: StorefrontDetails) -> PhotoView | None:
    """Выключение обложки не удаляет снимок из галереи магазина."""
    return details.photos[0] if point.show_cover and details.photos else None


def product_tile(product: Product, photo: PhotoView) -> ProductTile:
    return ProductTile(
        product.id, product.name, photo, product.price, product.price_unit, product.availability
    )
