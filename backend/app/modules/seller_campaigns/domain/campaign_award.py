import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import ForeignKey, String, UniqueConstraint, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column
from uuid6 import uuid7

from app.core.database import Base
from app.modules.catalog.domain.legal_status import INN_MAX_LENGTH
from app.modules.seller_campaigns.domain.campaign import (
    EXTRA_BENEFITS_MAX_LENGTH,
    SellerCampaign,
)

# Выданное место: за кем, за какую точку, в какой строке мест и что обещано.
# Место навсегда: его не отнимают ни порог, ни правка акции, ни блокировка
# продавца. Пропадает, только если удалили акцию или аккаунт продавца.
# Обещанное (срок Pro, пункты) копируется сюда в момент выдачи: правка
# условий акции не меняет выданного


class SellerCampaignAward(Base):
    __tablename__ = "seller_campaign_awards"
    # Одно место в акции на аккаунт и на ИНН — во всех городах. Даже если
    # точку удалили, второй аккаунт с тем же ИНН места не получит
    __table_args__ = (
        UniqueConstraint(
            "campaign_id", "seller_id", name="uq_seller_campaign_awards_campaign_id_seller_id"
        ),
        UniqueConstraint("campaign_id", "inn", name="uq_seller_campaign_awards_campaign_id_inn"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid7)
    campaign_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("seller_campaigns.id", ondelete="CASCADE")
    )
    # Строка мест, в которой занято место. Без каскада: строку с занятыми
    # местами база удалить не даст. Индекс — счёт занятых мест
    places_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("seller_campaign_places.id"), index=True
    )
    # Удалили аккаунт — место освобождается. Индекс — места продавца в кабинете
    seller_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    inn: Mapped[str] = mapped_column(String(INN_MAX_LENGTH))
    # Точка, которая заняла место. Удалили точку — место остаётся за продавцом
    trade_point_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("trade_points.id", ondelete="SET NULL")
    )
    pro_months: Mapped[int]
    extra_benefits: Mapped[str | None] = mapped_column(String(EXTRA_BENEFITS_MAX_LENGTH))
    awarded_at: Mapped[datetime]


# Записать место. Коммитит вызвавший
def add_award(
    session: AsyncSession,
    campaign: SellerCampaign,
    places_id: uuid.UUID,
    seller_id: uuid.UUID,
    inn: str,
    trade_point_id: uuid.UUID,
    now: datetime,
) -> SellerCampaignAward:
    award = SellerCampaignAward(
        id=uuid7(),
        campaign_id=campaign.id,
        places_id=places_id,
        seller_id=seller_id,
        inn=inn,
        trade_point_id=trade_point_id,
        pro_months=campaign.pro_months,
        extra_benefits=campaign.extra_benefits,
        awarded_at=now,
    )
    session.add(award)
    return award


# Сколько мест занято в каждой из строк: {id строки: занято}
async def count_taken_places(
    session: AsyncSession, places_ids: Sequence[uuid.UUID]
) -> dict[uuid.UUID, int]:
    if not places_ids:
        return {}
    rows = await session.execute(
        select(SellerCampaignAward.places_id, func.count())
        .where(SellerCampaignAward.places_id.in_(places_ids))
        .group_by(SellerCampaignAward.places_id)
    )
    return {places_id: count for places_id, count in rows}


# Акции из списка, где место на этот ИНН уже закреплено — за любым аккаунтом.
# Кабинету: объяснить продавцу, почему место ему не достанется
async def find_campaigns_with_inn(
    session: AsyncSession, inn: str, campaign_ids: Sequence[uuid.UUID]
) -> frozenset[uuid.UUID]:
    if not campaign_ids:
        return frozenset()
    return frozenset(
        await session.scalars(
            select(SellerCampaignAward.campaign_id).where(
                SellerCampaignAward.inn == inn,
                SellerCampaignAward.campaign_id.in_(campaign_ids),
            )
        )
    )


# Кто уже получил место в акции — аккаунты и ИНН, во всех городах
@dataclass(frozen=True)
class CampaignHolders:
    seller_ids: frozenset[uuid.UUID]
    inns: frozenset[str]


async def find_campaign_holders(session: AsyncSession, campaign_id: uuid.UUID) -> CampaignHolders:
    rows = (
        await session.execute(
            select(SellerCampaignAward.seller_id, SellerCampaignAward.inn).where(
                SellerCampaignAward.campaign_id == campaign_id
            )
        )
    ).all()
    return CampaignHolders(
        seller_ids=frozenset(seller_id for seller_id, _ in rows),
        inns=frozenset(inn for _, inn in rows),
    )
