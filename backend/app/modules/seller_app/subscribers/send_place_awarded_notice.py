import asyncio
import uuid
from dataclasses import dataclass

from celery import shared_task
from sqlalchemy import select

from app.core.database import worker_session
from app.core.email_templating import render_html, render_text
from app.core.mailer import send_email
from app.core.settings import settings
from app.core.task_retries import RETRY_ON_ANY_ERROR
from app.modules.auth.domain.user import User, is_user_blocked
from app.modules.cities.domain.city import City
from app.modules.seller_campaigns.domain.campaign import SellerCampaign, benefit_lines
from app.modules.seller_campaigns.domain.campaign_award import SellerCampaignAward
from app.modules.seller_campaigns.domain.campaign_run import (
    SellerCampaignPlaces,
    SellerCampaignRun,
)

# Письмо продавцу: за ним закреплено место в акции. Событие пишет раздача мест
# (seller_campaigns), письмо со ссылкой в кабинет — дело сценариев продавца.
# Обещанное (срок Pro, пункты) берём из записи места, а не из акции: правка
# акции после выдачи его не меняет

SUBJECT = "За вами закреплено место на Donseller"
TEMPLATE = "seller_app/emails/place_awarded"


@dataclass(frozen=True)
class PlaceAwardedLetter:
    recipient: str
    campaign_title: str
    city_prepositional_name: str
    pro_text: str | None
    benefits: tuple[str, ...]
    link: str


# «1 месяц», «2 месяца», «12 месяцев»
def months_text(count: int) -> str:
    if count % 10 == 1 and count % 100 != 11:
        word = "месяц"
    elif count % 10 in (2, 3, 4) and count % 100 not in (12, 13, 14):
        word = "месяца"
    else:
        word = "месяцев"
    return f"{count} {word}"


@shared_task(name="seller_app.send_place_awarded_notice", **RETRY_ON_ANY_ERROR)
def send_place_awarded_notice(award_id: str) -> None:
    letter = asyncio.run(_load_letter(uuid.UUID(award_id)))
    if letter is None:
        return
    context = {
        "campaign_title": letter.campaign_title,
        "city_prepositional_name": letter.city_prepositional_name,
        "pro_text": letter.pro_text,
        "benefits": letter.benefits,
        "link": letter.link,
    }
    send_email(
        letter.recipient,
        SUBJECT,
        render_text(f"{TEMPLATE}.txt", **context),
        render_html(f"{TEMPLATE}.html", subject=SUBJECT, **context),
    )


# Письма нет, если места уже нет (акцию удалили), продавца нет или он
# заблокирован: кабинет ему закрыт
async def _load_letter(award_id: uuid.UUID) -> PlaceAwardedLetter | None:
    async with worker_session() as session:
        row = (
            await session.execute(
                select(SellerCampaignAward, SellerCampaign.title, City.prepositional_name)
                .join(SellerCampaign, SellerCampaign.id == SellerCampaignAward.campaign_id)
                .join(SellerCampaignPlaces, SellerCampaignPlaces.id == SellerCampaignAward.places_id)
                .join(SellerCampaignRun, SellerCampaignRun.id == SellerCampaignPlaces.run_id)
                .join(City, City.id == SellerCampaignRun.city_id)
                .where(SellerCampaignAward.id == award_id)
            )
        ).first()
        if row is None:
            return None
        award, campaign_title, city_prepositional_name = row
        seller = await session.get(User, award.seller_id)
        if seller is None or is_user_blocked(seller):
            return None
        points_path = f"{settings.FRONTEND_URL}/account/points"
        return PlaceAwardedLetter(
            recipient=seller.email,
            campaign_title=campaign_title,
            city_prepositional_name=city_prepositional_name,
            pro_text=(
                f"Pro бесплатно на {months_text(award.pro_months)} с дня открытия Donseller "
                f"{city_prepositional_name}"
                if award.pro_months
                else None
            ),
            benefits=benefit_lines(award.extra_benefits),
            link=f"{points_path}/{award.trade_point_id}" if award.trade_point_id else points_path,
        )
