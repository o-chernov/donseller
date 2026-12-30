"""Одна афиша продавца. Показ вычисляется при чтении, решение хранится отдельно от точки."""

import uuid
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from sqlalchemy import ForeignKey, Select, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column, relationship
from uuid6 import uuid7

from app.core.database import Base
from app.core.errors import AppError, ValidationFailed
from app.core.identifiers import parse_uuid
from app.core.local_time import local_day_start_utc
from app.core.text_input import clean_single_line
from app.modules.catalog.domain.banner_publication import (
    BannerHiddenReason,
    BannerTarget,
    CategoryTarget,
    ProductTarget,
    target_product_condition,
)
from app.modules.catalog.domain.errors import (
    BannerPeriodInvalid,
    BannerTargetInvalid,
    BannerTitleInvalid,
    ModerationItemChanged,
    PhotoUnavailable,
)
from app.modules.catalog.domain.moderation import (
    PHOTOS_CONTENT_KEY,
    ModeratedContent,
    ModeratedItemKind,
    ModerationStatus,
    ModerationSubject,
)
from app.modules.catalog.domain.product import Product
from app.modules.catalog.domain.storefront import (
    in_stock_condition,
    public_trade_point_condition,
    storefront_product_condition,
)
from app.modules.catalog.domain.trade_point import (
    TradePoint,
    require_city_for_moderation,
)
from app.modules.photos.domain.photo import Photo

BANNER_TITLE_LIMIT = 90


class StorefrontBanner(Base):
    """Ссылку на фото учитывает фоновая уборка через PHOTO_USAGES."""

    __tablename__ = "storefront_banners"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid7)
    trade_point_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("trade_points.id", ondelete="CASCADE"), unique=True
    )
    title: Mapped[str]
    photo_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("photos.id"), index=True)
    photo: Mapped[Photo] = relationship(lazy="raise")
    starts_at: Mapped[datetime]
    ends_at: Mapped[datetime]
    is_enabled: Mapped[bool] = mapped_column(default=True)
    # При записи ровно одна цель. После удаления товара допускается потеря цели.
    product_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("products.id", ondelete="SET NULL"), index=True
    )
    category_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("product_categories.id"))
    moderation_status: Mapped[ModerationStatus]
    moderation_requested_at: Mapped[datetime]


def banner_target(banner: StorefrontBanner) -> BannerTarget | None:
    if banner.product_id and not banner.category_id:
        return ProductTarget(banner.product_id)
    if banner.category_id and not banner.product_id:
        return CategoryTarget(banner.category_id)
    return None


@dataclass(frozen=True)
class BannerInput:
    """Необработанные поля. Видимость меняется отдельной командой."""

    title: str = ""
    photo_id: str = ""
    first_day: str = ""
    last_day: str = ""
    product_id: str = ""
    category_id: str = ""


@dataclass(frozen=True)
class BannerFields:
    title: str
    photo_id: uuid.UUID
    starts_at: datetime
    ends_at: datetime
    target: BannerTarget


def parse_banner_input(raw: BannerInput) -> BannerFields:
    """Проверить текст, фото, срок и ровно одну внутреннюю цель либо ValidationFailed.

    Местные даты включены целиком. Границы UTC получить через local_day_start_utc
    для первого и следующего за последним дня. Владение и цель проверяет сервис.
    """
    errors: list[AppError] = []
    title = clean_single_line(raw.title)
    if not title or len(title) > BANNER_TITLE_LIMIT:
        errors.append(BannerTitleInvalid(max_length=BANNER_TITLE_LIMIT))
    photo_id = parse_uuid(raw.photo_id)
    if not photo_id:
        errors.append(PhotoUnavailable())
    try:
        first_day, last_day = date.fromisoformat(raw.first_day), date.fromisoformat(raw.last_day)
        starts_at = local_day_start_utc(first_day)
        ends_at = local_day_start_utc(last_day + timedelta(days=1))
        if starts_at >= ends_at:
            errors.append(BannerPeriodInvalid())
    except (ValueError, OverflowError):
        errors.append(BannerPeriodInvalid())
    product_id = parse_uuid(raw.product_id)
    category_id = parse_uuid(raw.category_id)
    target = None
    if product_id and not raw.category_id:
        target = ProductTarget(product_id)
    elif category_id and not raw.product_id:
        target = CategoryTarget(category_id)
    else:
        errors.append(BannerTargetInvalid())
    if errors or not photo_id or not target:
        raise ValidationFailed(errors)
    return BannerFields(title, photo_id, starts_at, ends_at, target)


async def banner_hidden_reason(
    session: AsyncSession, banner: StorefrontBanner, now: datetime
) -> BannerHiddenReason | None:
    """Единое правило показа для кабинета и сайта. None разрешает показ.

    Проверить точку, включённость, одобрение и starts_at <= now < ends_at
    до запроса к цели. Нужен доступный товар в продаже или такой товар
    в категории этой точки. После возвращения в продажу повторное решение не нужно.
    """
    photo = await session.get(Photo, banner.photo_id)
    if photo is None or photo.withdrawn_at is not None:
        return BannerHiddenReason.WITHDRAWN
    if not banner.is_enabled:
        return BannerHiddenReason.DISABLED
    target = banner_target(banner)
    if target is None:
        return BannerHiddenReason.MISSING_TARGET
    if banner.moderation_status != ModerationStatus.APPROVED:
        return BannerHiddenReason.NOT_APPROVED
    if photo.needs_publication:
        return BannerHiddenReason.PUBLISHING
    if now < banner.starts_at:
        return BannerHiddenReason.NOT_STARTED
    if now >= banner.ends_at:
        return BannerHiddenReason.EXPIRED
    if not await session.scalar(
        select(TradePoint.id).where(
            TradePoint.id == banner.trade_point_id, public_trade_point_condition()
        )
    ):
        return BannerHiddenReason.POINT_UNAVAILABLE
    available = await session.scalar(
        select(Product.id)
        .where(
            storefront_product_condition(banner.trade_point_id),
            target_product_condition(target),
            in_stock_condition(),
        )
        .limit(1)
    )
    return None if available else BannerHiddenReason.TARGET_UNAVAILABLE


def banner_moderated_content(banner: StorefrontBanner) -> ModeratedContent:
    """Снимок заголовка, PHOTOS_CONTENT_KEY, срока и цели без флага включения.

    Для needs_moderation_after_edit и журнала использовать один формат JSON.
    """
    return {
        "title": banner.title,
        PHOTOS_CONTENT_KEY: [str(banner.photo_id)],
        "starts_at": banner.starts_at.isoformat(),
        "ends_at": banner.ends_at.isoformat(),
        "product_id": str(banner.product_id) if banner.product_id else None,
        "category_id": str(banner.category_id) if banner.category_id else None,
    }


def banner_moderation_subject(banner: StorefrontBanner, seller_id: uuid.UUID) -> ModerationSubject:
    """Подготовить актуальный снимок для record_approval или record_rejection."""
    return ModerationSubject(
        kind=ModeratedItemKind.STOREFRONT_BANNER,
        item_id=banner.id,
        item=banner,
        seller_id=seller_id,
        content=banner_moderated_content(banner),
    )


def banners_awaiting_moderation() -> Select[StorefrontBanner]:
    """Очередь ожидающих афиш доступных точек с существующей целью, старые первыми.

    Выборка и счётчик должны использовать один запрос. Учитывать выключенные
    афиши и будущие сроки, чтобы включение не требовало нового решения.
    """
    return (
        select(StorefrontBanner)
        .join(TradePoint, TradePoint.id == StorefrontBanner.trade_point_id)
        .where(
            StorefrontBanner.moderation_status == ModerationStatus.PENDING,
            public_trade_point_condition(),
            or_(StorefrontBanner.product_id.is_not(None), StorefrontBanner.category_id.is_not(None)),
        )
        .order_by(StorefrontBanner.moderation_requested_at, StorefrontBanner.id)
    )


async def lock_banner_for_moderation(
    session: AsyncSession, banner_id: uuid.UUID | None
) -> tuple[StorefrontBanner, uuid.UUID]:
    """Заблокировать точку, проверить город и цель, вернуть афишу и id продавца.

    Соблюсти тот же порядок блокировок, что при правке. Потеря цели или записи
    даёт ModerationItemChanged даже при прежнем moderation_requested_at.
    Окончательную проверку версии выполняет should_apply_verdict. Без commit.
    """
    point = await session.scalar(
        select(TradePoint)
        .join(StorefrontBanner, StorefrontBanner.trade_point_id == TradePoint.id)
        .where(StorefrontBanner.id == banner_id, public_trade_point_condition())
        .with_for_update(of=TradePoint)
    )
    if point is None:
        raise ModerationItemChanged()
    await require_city_for_moderation(session, point.city_id)
    banner = await session.scalar(
        select(StorefrontBanner)
        .where(StorefrontBanner.trade_point_id == point.id, StorefrontBanner.id == banner_id)
        .with_for_update()
    )
    if banner is None or banner_target(banner) is None:
        raise ModerationItemChanged()
    return banner, point.seller_id
