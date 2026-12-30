"""Видимость файла определяется всеми текущими размещениями, включая повторные."""

import uuid
from datetime import datetime

from sqlalchemy import ColumnElement, Select, or_, select, union_all
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.modules.catalog.domain.moderation import (
    AVATAR_CONTENT_KEY,
    PHOTOS_CONTENT_KEY,
    ModeratedItemKind,
    ModerationStatus,
    ModerationVerdict,
)
from app.modules.catalog.domain.moderation_decision import ModerationDecision
from app.modules.catalog.domain.moderation_queue import (
    products_awaiting_moderation,
    trade_points_awaiting_moderation,
)
from app.modules.catalog.domain.photo_publication import PhotoPublication
from app.modules.catalog.domain.product import Product
from app.modules.catalog.domain.product_photo import ProductPhoto
from app.modules.catalog.domain.storefront import public_trade_point_condition, visible_product_condition
from app.modules.catalog.domain.storefront_banner import (
    StorefrontBanner,
    banner_hidden_reason,
    banners_awaiting_moderation,
)
from app.modules.catalog.domain.trade_point import TradePoint
from app.modules.catalog.domain.trade_point_photo import TradePointPhoto
from app.modules.photos.domain.photo import Photo, PhotoFileSource, usable_photo_condition


def retryable_photos(
    point_id: uuid.UUID, seller_id: uuid.UUID, now: datetime,
) -> Select[tuple[PhotoPublication]]:
    """Доступен ручной повтор для своих заявок на паузе. Вызывающий проверяет точку."""
    placements = union_all(
        select(TradePoint.avatar_photo_id).where(TradePoint.id == point_id),
        select(TradePointPhoto.photo_id).where(TradePointPhoto.trade_point_id == point_id),
        select(ProductPhoto.photo_id).join(Product).where(Product.trade_point_id == point_id),
        select(StorefrontBanner.photo_id).where(StorefrontBanner.trade_point_id == point_id),
    )
    return (
        select(PhotoPublication).join(Photo)
        .where(
            Photo.id.in_(placements), Photo.uploaded_by == seller_id,
            Photo.file_source == PhotoFileSource.TEMPORARY, Photo.withdrawn_at.is_(None),
            PhotoPublication.failures > 0, PhotoPublication.attempt_id.is_(None),
            PhotoPublication.next_attempt_at > now,
        )
    )


def _point_uses_photo(photo_id: uuid.UUID) -> ColumnElement[bool]:
    # Начинаем с двух индексов по снимку, не перебирая публичные точки.
    placements = union_all(
        select(TradePoint.id).where(TradePoint.avatar_photo_id == photo_id),
        select(TradePointPhoto.trade_point_id).where(TradePointPhoto.photo_id == photo_id),
    )
    return TradePoint.id.in_(placements)


def _product_uses_photo(photo_id: uuid.UUID) -> ColumnElement[bool]:
    return select(ProductPhoto.photo_id).where(
        ProductPhoto.product_id == Product.id, ProductPhoto.photo_id == photo_id
    ).exists()


async def has_approved_placement(
    session: AsyncSession, photo_id: uuid.UUID, seller_id: uuid.UUID,
) -> bool:
    """Проверить и текущую связь, и снимок одобренной версии у того же продавца.

    Публикация файлов не зависит от видимости карточки, иначе ожидание
    готовности копий заблокировало бы само себя. Снятое с карточки фото
    может остаться в журнале. Достаточно одного другого действующего решения.
    """
    decision = ModerationDecision

    def confirmed(kind: ModeratedItemKind, item) -> ColumnElement[bool]:
        # Более позднее решение, в том числе отказ, отменяет прежнее основание.
        journal = aliased(ModerationDecision)
        latest = (
            select(journal.id)
            .where(journal.item_kind == kind, journal.item_id == item.id)
            .order_by(journal.created_at.desc(), journal.id.desc())
            .limit(1).correlate(item).scalar_subquery()
        )
        included = decision.checked_content[PHOTOS_CONTENT_KEY].contains([str(photo_id)])
        if kind == ModeratedItemKind.TRADE_POINT:
            included = or_(included, decision.checked_content[AVATAR_CONTENT_KEY].astext == str(photo_id))
        return (
            select(decision.id)
            .where(
                decision.id == latest,
                decision.seller_id == seller_id, decision.verdict == ModerationVerdict.APPROVED,
                decision.moderation_requested_at == item.moderation_requested_at, included,
            )
            .correlate(item)
            .exists()
        )

    point = select(TradePoint.id).where(
        TradePoint.seller_id == seller_id, TradePoint.moderation_status == ModerationStatus.APPROVED,
        _point_uses_photo(photo_id), confirmed(ModeratedItemKind.TRADE_POINT, TradePoint),
    )
    product = select(Product.id).join(TradePoint, TradePoint.id == Product.trade_point_id).where(
        TradePoint.seller_id == seller_id, Product.moderation_status == ModerationStatus.APPROVED,
        _product_uses_photo(photo_id), confirmed(ModeratedItemKind.PRODUCT, Product),
    )
    banner = (
        select(StorefrontBanner.id)
        .join(TradePoint, TradePoint.id == StorefrontBanner.trade_point_id)
        .where(
            TradePoint.seller_id == seller_id,
            StorefrontBanner.moderation_status == ModerationStatus.APPROVED,
            StorefrontBanner.photo_id == photo_id,
            confirmed(ModeratedItemKind.STOREFRONT_BANNER, StorefrontBanner),
        )
    )
    return bool(await session.scalar(select(or_(point.exists(), product.exists(), banner.exists()))))


async def is_public_photo(session: AsyncSession, photo_id: uuid.UUID, now: datetime) -> bool:
    """Проверить публикацию точки, товара или действующей афиши на момент запроса."""
    point = select(TradePoint.id).where(public_trade_point_condition(), _point_uses_photo(photo_id))
    product = (
        select(Product.id)
        .join(TradePoint, TradePoint.id == Product.trade_point_id)
        .where(public_trade_point_condition(), visible_product_condition(), _product_uses_photo(photo_id))
    )
    if await session.scalar(select(or_(point.exists(), product.exists()))):
        return True

    # Афиша зависит ещё и от времени и доступности цели. Применяем правило витрины.
    banners = await session.scalars(select(StorefrontBanner).where(StorefrontBanner.photo_id == photo_id))
    for banner in banners:
        if await banner_hidden_reason(session, banner, now) is None:
            return True
    return False


def late_photo_reviews() -> Select[tuple[Photo]]:
    """Риск после одобрения, в том числе до доставки или у старого снимка.

    Черновики без решения сюда не попадают. Уже опубликованный файл может
    остаться по прямому адресу даже после удаления последнего размещения.
    """
    approved = ModerationStatus.APPROVED
    # Искать по id отмеченного файла, без загрузки списка всех размещений витрины.
    avatar = select(TradePoint.id).where(TradePoint.avatar_photo_id == Photo.id, TradePoint.moderation_status == approved)
    point = select(TradePointPhoto.photo_id).join(TradePoint).where(
        TradePointPhoto.photo_id == Photo.id, TradePoint.moderation_status == approved,
    )
    product = select(ProductPhoto.photo_id).join(Product).where(
        ProductPhoto.photo_id == Photo.id, Product.moderation_status == approved,
    )
    banner = select(StorefrontBanner.id).where(
        StorefrontBanner.photo_id == Photo.id, StorefrontBanner.moderation_status == approved,
    )
    return select(Photo).where(
        Photo.review_requested_at.is_not(None), Photo.uploaded_by.is_not(None), usable_photo_condition(),
        or_(Photo.file_source == PhotoFileSource.PUBLISHED, avatar.exists(), point.exists(),
            product.exists(), banner.exists()),
    )


async def is_photo_awaiting_moderation(session: AsyncSession, photo_id: uuid.UUID) -> bool:
    """Администратору доступны снимки из актуальных очередей, включая будущие афиши."""
    return bool(await session.scalar(select(or_(
        trade_points_awaiting_moderation().where(_point_uses_photo(photo_id)).exists(),
        products_awaiting_moderation().where(_product_uses_photo(photo_id)).exists(),
        banners_awaiting_moderation().where(StorefrontBanner.photo_id == photo_id).exists(),
        late_photo_reviews().where(Photo.id == photo_id).exists(),
    ))))
