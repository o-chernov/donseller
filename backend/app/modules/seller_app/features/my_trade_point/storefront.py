"""Часть «Моей точки». Вызывается после проверки владельца в load_trade_point_page."""

import uuid
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.catalog.domain.banner_publication import BannerHiddenReason
from app.modules.catalog.domain.moderation import ModerationStatus
from app.modules.catalog.domain.phone_reveal_count import (
    find_reveal_counts,
    reveal_month,
)
from app.modules.catalog.domain.storefront import public_trade_point_condition
from app.modules.catalog.domain.storefront_banner import (
    StorefrontBanner,
    banner_hidden_reason,
)
from app.modules.catalog.domain.trade_point import TradePoint
from app.modules.catalog.domain.trade_point_phone import TradePointPhone
from app.modules.seller_app.domain.phone_reveal_summary import (
    MonthlyTotal,
    PhoneRevealMetric,
    PhoneRevealSummaryStrategy,
)

# Выбор отчёта в одном месте. Шаблон перебирает все полученные показатели.
PHONE_REVEAL_SUMMARY: PhoneRevealSummaryStrategy = MonthlyTotal()


@dataclass(frozen=True)
class StorefrontPanel:
    trade_point_id: uuid.UUID
    # None исключает публичные действия. Предпросмотр остаётся доступен по id.
    public_slug: str | None
    cover_enabled: bool
    banner_enabled: bool | None
    banner_status: ModerationStatus | None
    banner_hidden_reason: BannerHiddenReason | None
    phone_status: ModerationStatus | None
    month: datetime
    metrics: tuple[PhoneRevealMetric, ...]


async def load_storefront_panel(
    session: AsyncSession,
    owned_point: TradePoint,
    now: datetime,
    summary: PhoneRevealSummaryStrategy,
) -> StorefrontPanel:
    """Собрать панель для уже проверенной find_seller_trade_point точки.

    Использовать public_trade_point_condition, banner_hidden_reason и reveal_month.
    Передать summary количества только этой точки и месяца. Публичный адрес
    и ссылку на предпросмотр строит pages.py. Без commit и повторной загрузки точки.
    """
    month = reveal_month(now)
    counts = await find_reveal_counts(session, owned_point.id, month)
    slug = await session.scalar(
        select(TradePoint.slug).where(TradePoint.id == owned_point.id, public_trade_point_condition())
    )
    banner = await session.scalar(
        select(StorefrontBanner).where(StorefrontBanner.trade_point_id == owned_point.id)
    )
    status = await session.scalar(
        select(TradePointPhone.status).where(TradePointPhone.trade_point_id == owned_point.id)
    )
    return StorefrontPanel(
        trade_point_id=owned_point.id,
        public_slug=slug,
        cover_enabled=owned_point.show_cover,
        banner_status=banner.moderation_status if banner else None,
        banner_enabled=banner.is_enabled if banner else None,
        banner_hidden_reason=await banner_hidden_reason(session, banner, now) if banner else None,
        phone_status=status,
        month=month,
        metrics=summary.summarize(counts),
    )
