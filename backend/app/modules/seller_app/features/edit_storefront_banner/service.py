"""Продавец управляет одной афишей своей точки независимо от её обложки."""

import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from uuid6 import uuid7

from app.core.local_time import DISPLAY_TIMEZONE
from app.modules.catalog.domain.banner_publication import (
    BannerHiddenReason,
    CategoryTarget,
    ProductTarget,
    require_banner_target,
)
from app.modules.catalog.domain.moderation import (
    ModeratedItemKind,
    ModerationStatus,
    needs_moderation_after_edit,
    send_to_moderation,
)
from app.modules.catalog.domain.moderation_decision import (
    RejectionNotice,
    find_rejection_notice,
)
from app.modules.catalog.domain.photo_set import find_photos_to_place
from app.modules.catalog.domain.product import Product
from app.modules.catalog.domain.product_category import CategoryOption, ProductCategory
from app.modules.catalog.domain.storefront import visible_product_condition
from app.modules.catalog.domain.storefront_banner import (
    BannerInput,
    StorefrontBanner,
    banner_hidden_reason,
    banner_moderated_content,
    parse_banner_input,
)
from app.modules.catalog.domain.trade_point import find_seller_trade_point


@dataclass(frozen=True)
class BannerProductOption:
    id: uuid.UUID
    name: str


@dataclass(frozen=True)
class BannerForm:
    trade_point_id: uuid.UUID
    values: BannerInput
    products: tuple[BannerProductOption, ...]
    categories: tuple[CategoryOption, ...]
    status: ModerationStatus | None
    hidden_reason: BannerHiddenReason | None
    rejection: RejectionNotice | None


async def load_banner_form(
    session: AsyncSession, seller_id: uuid.UUID, trade_point_id: uuid.UUID | None, now: datetime
) -> BannerForm:
    """Для владельца загрузить текущие поля, доступные цели и причину скрытия.

    Даты показать в местном времени включительно. Удалённая цель требует
    нового выбора. Чужая точка даёт TradePointNotFound. Только чтение.
    """
    point = await find_seller_trade_point(session, seller_id, trade_point_id)
    rows = (
        await session.execute(
            select(Product.id, Product.name, ProductCategory.id, ProductCategory.name)
            .join(ProductCategory, ProductCategory.id == Product.category_id)
            .where(Product.trade_point_id == point.id, visible_product_condition())
            .order_by(ProductCategory.position, Product.name, Product.id)
        )
    ).all()
    products = tuple(BannerProductOption(id_, name) for id_, name, _, _ in rows)
    categories = tuple(dict.fromkeys(CategoryOption(id_, name) for _, _, id_, name in rows))
    banner = await session.scalar(
        select(StorefrontBanner).where(StorefrontBanner.trade_point_id == point.id)
    )
    if banner is None:
        return BannerForm(point.id, BannerInput(), products, categories, None, None, None)
    hidden_reason = await banner_hidden_reason(session, banner, now)
    values = BannerInput(
        title=banner.title,
        photo_id="" if hidden_reason == BannerHiddenReason.WITHDRAWN else str(banner.photo_id),
        first_day=banner.starts_at.astimezone(DISPLAY_TIMEZONE).date().isoformat(),
        last_day=(banner.ends_at.astimezone(DISPLAY_TIMEZONE).date() - timedelta(days=1)).isoformat(),
        product_id=str(banner.product_id or ""),
        category_id=str(banner.category_id or ""),
    )
    rejection = None
    if banner.moderation_status == ModerationStatus.REJECTED:
        rejection = await find_rejection_notice(
            session, ModeratedItemKind.STOREFRONT_BANNER, banner.id, banner.moderation_requested_at
        )
    return BannerForm(
        point.id,
        values,
        products,
        categories,
        banner.moderation_status,
        hidden_reason,
        rejection,
    )


async def save_banner(
    session: AsyncSession,
    seller_id: uuid.UUID,
    trade_point_id: uuid.UUID | None,
    raw: BannerInput,
    now: datetime,
) -> bool:
    """Сохранить афишу владельца. Вернуть, была ли она отправлена на проверку.

    Сначала заблокировать свою точку. Вызвать parse_banner_input, проверить
    цель через require_banner_target и фото через find_photos_to_place.
    Ошибки полей — ValidationFailed.
    Сверить снимки через needs_moderation_after_edit. При изменении заголовка,
    фото, срока или цели вызвать send_to_moderation только для афиши.
    Сохранить выбор видимости. Гонка создания защищена UNIQUE. Один commit.
    """
    point = await find_seller_trade_point(session, seller_id, trade_point_id, for_update=True)
    fields = parse_banner_input(raw)
    await require_banner_target(session, point.id, fields.target)
    await find_photos_to_place(session, seller_id, [fields.photo_id])
    banner = await session.scalar(
        select(StorefrontBanner).where(StorefrontBanner.trade_point_id == point.id).with_for_update()
    )
    before = None
    if banner is None:
        banner = StorefrontBanner(id=uuid7(), trade_point_id=point.id)
        session.add(banner)
    else:
        before = banner_moderated_content(banner)
    banner.title = fields.title
    banner.photo_id = fields.photo_id
    banner.starts_at = fields.starts_at
    banner.ends_at = fields.ends_at
    banner.product_id = fields.target.product_id if isinstance(fields.target, ProductTarget) else None
    banner.category_id = fields.target.category_id if isinstance(fields.target, CategoryTarget) else None
    submitted = before is None or needs_moderation_after_edit(
        banner, before, banner_moderated_content(banner)
    )
    if submitted:
        # Даже две правки с одинаковым временем должны различаться для модератора.
        version = (
            now
            if before is None
            else max(now, banner.moderation_requested_at + timedelta(microseconds=1))
        )
        send_to_moderation(banner, version)
    await session.commit()
    return submitted


async def set_banner_enabled(
    session: AsyncSession, seller_id: uuid.UUID, trade_point_id: uuid.UUID | None, enabled: bool
) -> None:
    """Установить флаг под блокировкой своей точки и завершить транзакцию.

    Чужая точка даёт TradePointNotFound. Не создавать пустую афишу. Повтор
    не меняет версию, срок и одобрение. Видимость заново вычисляется при чтении.
    """
    point = await find_seller_trade_point(session, seller_id, trade_point_id, for_update=True)
    banner = await session.scalar(
        select(StorefrontBanner).where(StorefrontBanner.trade_point_id == point.id).with_for_update()
    )
    if banner is not None:
        banner.is_enabled = enabled
    await session.commit()
