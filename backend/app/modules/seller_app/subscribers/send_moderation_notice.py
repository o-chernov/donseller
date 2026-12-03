import asyncio
import uuid
from dataclasses import dataclass

from celery import shared_task
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import worker_session
from app.core.email_templating import render_html, render_text
from app.core.mailer import send_email
from app.core.settings import settings
from app.core.task_retries import RETRY_ON_ANY_ERROR
from app.modules.auth.domain.user import User, is_user_blocked
from app.modules.catalog.domain.moderation import (
    ModeratedItemKind,
    ModerationVerdict,
    RejectionReason,
)
from app.modules.catalog.domain.moderation_decision import ModerationDecision
from app.modules.catalog.domain.product import Product
from app.modules.catalog.domain.trade_point import TradePoint

# Письмо продавцу о решении проверки: точка одобрена, точка отклонена, товар
# отклонён. Событие пишет правило catalog, поэтому письмо придёт и по решению
# админа, и по решению ИИ. Ссылки ведут на страницы продавца — поэтому
# подписчик здесь, а не в catalog: базовый модуль адресов страниц не знает

# Тема и шаблоны для каждого вида решения. Тема постоянная, без текста
# продавца: название точки или товара — только в теле письма
_LETTERS: dict[tuple[ModeratedItemKind, ModerationVerdict], tuple[str, str]] = {
    (ModeratedItemKind.TRADE_POINT, ModerationVerdict.APPROVED): (
        "Точка на Donseller одобрена",
        "seller_app/emails/trade_point_approved",
    ),
    (ModeratedItemKind.TRADE_POINT, ModerationVerdict.REJECTED): (
        "Точка на Donseller не прошла проверку",
        "seller_app/emails/trade_point_rejected",
    ),
    (ModeratedItemKind.PRODUCT, ModerationVerdict.REJECTED): (
        "Товар на Donseller не прошёл проверку",
        "seller_app/emails/product_rejected",
    ),
}


# Всё для письма: кому, о чём и ссылка в кабинет
@dataclass(frozen=True)
class ModerationLetter:
    recipient: str
    item_kind: ModeratedItemKind
    verdict: ModerationVerdict
    # Название, каким его видел проверяющий (копия в журнале)
    item_name: str
    reason: RejectionReason | None
    comment: str | None
    link: str


@shared_task(name="seller_app.send_moderation_notice", **RETRY_ON_ANY_ERROR)
def send_moderation_notice(decision_id: str) -> None:
    letter = asyncio.run(_load_letter(uuid.UUID(decision_id)))
    # Об одобренном товаре письма нет: такого события не публикуют
    letter_kind = _LETTERS.get((letter.item_kind, letter.verdict)) if letter else None
    if letter is None or letter_kind is None:
        return
    subject, template = letter_kind
    context = {
        "item_name": letter.item_name,
        "reason": letter.reason,
        "comment": letter.comment,
        "link": letter.link,
    }
    send_email(
        letter.recipient,
        subject,
        render_text(f"{template}.txt", **context),
        render_html(f"{template}.html", subject=subject, **context),
    )


# Письмо по решению из журнала. Письма нет, если решения или продавца уже
# нет, продавец заблокирован (кабинет ему закрыт) или запись удалена —
# ссылке некуда вести. Задачи Celery синхронные: async-запрос к базе —
# через asyncio.run, с отдельным подключением на запуск
async def _load_letter(decision_id: uuid.UUID) -> ModerationLetter | None:
    async with worker_session() as session:
        decision = await session.get(ModerationDecision, decision_id)
        if decision is None:
            return None
        seller = await session.get(User, decision.seller_id)
        if seller is None or is_user_blocked(seller):
            return None
        link = await _cabinet_link(session, decision)
        if link is None:
            return None
        return ModerationLetter(
            recipient=seller.email,
            item_kind=decision.item_kind,
            verdict=decision.verdict,
            item_name=decision.checked_content.get("name") or "",
            reason=decision.reason,
            comment=decision.comment,
            link=link,
        )


# Куда ведёт письмо: одобрена точка — добавить товар, отказ — исправить
# запись (на странице правки — причина и контакты). Запись удалена — None
async def _cabinet_link(session: AsyncSession, decision: ModerationDecision) -> str | None:
    if decision.item_kind == ModeratedItemKind.TRADE_POINT:
        trade_point = await session.get(TradePoint, decision.item_id)
        if trade_point is None:
            return None
        point_path = f"{settings.FRONTEND_URL}/account/points/{trade_point.id}"
        if decision.verdict == ModerationVerdict.APPROVED:
            return f"{point_path}/products/new"
        return f"{point_path}/edit"
    product = await session.get(Product, decision.item_id)
    if product is None:
        return None
    return (
        f"{settings.FRONTEND_URL}/account/points/{product.trade_point_id}"
        f"/products/{product.id}/edit"
    )
