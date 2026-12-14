import uuid

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import ValidationFailed
from app.core.outbox import add_event
from app.core.text_input import clean_multiline
from app.modules.seller_campaigns.domain.campaign import ensure_deletion_confirmed, find_campaign
from app.modules.seller_campaigns.domain.campaign_award import SellerCampaignAward
from app.modules.seller_campaigns.domain.campaign_run import SellerCampaignRun
from app.modules.seller_campaigns.domain.errors import CampaignNotFound, CancellationNoteTooLong
from app.modules.seller_campaigns.domain.events import SellerCampaignEvent

# Удаление акции вместе с выданными местами. Нужно прежде всего для проверки
# на сервере: создали акцию «Проверка», раздали места тестовым продавцам,
# удалили. Для настоящей акции это нарушение обещания, поэтому — только
# после ввода названия, а получившим место уходит письмо с пояснением

CANCELLATION_NOTE_MAX_LENGTH = 500


def parse_cancellation_note(raw_note: str) -> str | None:
    note = clean_multiline(raw_note) or None
    if note is not None and len(note) > CANCELLATION_NOTE_MAX_LENGTH:
        raise ValidationFailed([CancellationNoteTooLong(max_length=CANCELLATION_NOTE_MAX_LENGTH)])
    return note


# Удалить акцию. Строки акции в городах блокируются: раздача мест дождётся
# конца удаления и не выдаст место в удаляемой акции. Блокируются они раньше
# самой акции, как у раздачи: раздача держит акцию в городе и, записывая
# место, ждёт строку акции (внешний ключ). Возьми удаление акцию первой — оба
# ждали бы друг друга, и база оборвала бы одно из действий. События для писем —
# в той же транзакции: в них название и пояснение, потому что самой акции
# к отправке письма уже не будет. Возвращает, сколько мест пропало.
# Коммитит вызвавший сервис
async def delete_campaign(
    session: AsyncSession, campaign_id: uuid.UUID | None, raw_title: str, raw_note: str
) -> int:
    if campaign_id is None:
        raise CampaignNotFound()
    await session.execute(
        select(SellerCampaignRun.id)
        .where(SellerCampaignRun.campaign_id == campaign_id)
        .with_for_update()
    )
    campaign = await find_campaign(session, campaign_id, for_update=True)
    ensure_deletion_confirmed(campaign, raw_title)
    note = parse_cancellation_note(raw_note)
    seller_ids = list(
        await session.scalars(
            select(SellerCampaignAward.seller_id).where(
                SellerCampaignAward.campaign_id == campaign.id
            )
        )
    )
    for seller_id in seller_ids:
        add_event(
            session,
            SellerCampaignEvent.CAMPAIGN_CANCELLED,
            {"seller_id": str(seller_id), "campaign_title": campaign.title, "note": note},
        )
    # Сначала места продавцов: строку мест, на которую они ссылаются, база
    # не удалит. Потом акция — акции в городах и строки мест удалит каскад
    await session.execute(
        delete(SellerCampaignAward).where(SellerCampaignAward.campaign_id == campaign.id)
    )
    await session.delete(campaign)
    return len(seller_ids)
