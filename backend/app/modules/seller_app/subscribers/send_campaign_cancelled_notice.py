import asyncio
import uuid

from celery import shared_task

from app.core.database import worker_session
from app.core.email_templating import render_html, render_text
from app.core.mailer import send_email
from app.core.task_retries import RETRY_ON_ANY_ERROR
from app.modules.auth.domain.user import User, is_user_blocked

# Письмо продавцу: акцию, в которой у него было место, удалили. Самой акции
# к отправке уже нет, поэтому название и пояснение админа приходят
# в событии. Заблокированному не пишем: кабинет ему закрыт

SUBJECT = "Акция на Donseller отменена"
TEMPLATE = "seller_app/emails/campaign_cancelled"


@shared_task(name="seller_app.send_campaign_cancelled_notice", **RETRY_ON_ANY_ERROR)
def send_campaign_cancelled_notice(seller_id: str, campaign_title: str, note: str | None) -> None:
    recipient = asyncio.run(_recipient(uuid.UUID(seller_id)))
    if recipient is None:
        return
    context = {"campaign_title": campaign_title, "note": note}
    send_email(
        recipient,
        SUBJECT,
        render_text(f"{TEMPLATE}.txt", **context),
        render_html(f"{TEMPLATE}.html", subject=SUBJECT, **context),
    )


async def _recipient(seller_id: uuid.UUID) -> str | None:
    async with worker_session() as session:
        seller = await session.get(User, seller_id)
        if seller is None or is_user_blocked(seller):
            return None
        return seller.email
