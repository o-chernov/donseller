import logging
import uuid
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import worker_session
from app.core.outbox import add_event
from app.modules.seller_campaigns.domain.award_planning import find_planned_awards
from app.modules.seller_campaigns.domain.campaign_award import add_award
from app.modules.seller_campaigns.domain.campaign_run import (
    SellerCampaignRun,
    run_details,
    running_condition,
)
from app.modules.seller_campaigns.domain.events import SellerCampaignEvent

# Раздача мест по расписанию (раз в минуту, worker.py). Проход смотрит
# на итог, а не на события: место положено, если точка подходит под
# стратегию и в строке есть свободное место — неважно, почему так стало
# (одобрили товар, снизили порог, добавили мест, сняли паузу). Поэтому
# ничего не теряется, даже если воркер стоял.
# Каждая акция в городе — своя транзакция: строка акции заблокирована
# (FOR NO KEY UPDATE), правка мест, пауза и удаление в админке ждут конца
# раздачи. Занятые места считаются уже после блокировки

logger = logging.getLogger(__name__)


# Выдать места. Возвращает, сколько выдано
async def award_places(now: datetime) -> int:
    async with worker_session() as session:
        run_ids = list(
            await session.scalars(
                select(SellerCampaignRun.id)
                .where(running_condition())
                .order_by(SellerCampaignRun.started_at, SellerCampaignRun.id)
            )
        )
        await session.rollback()
        awarded = 0
        for run_id in run_ids:
            try:
                awarded += await _award_run_places(session, run_id, now)
            except IntegrityError:
                # Тот же продавец в это же мгновение получил место этой акции
                # в другом городе: база не дала второе. Следующий проход
                # раздаст остальное
                await session.rollback()
                logger.warning("Раздача мест отложена до следующего прохода: акция в городе %s", run_id)
    return awarded


async def _award_run_places(session: AsyncSession, run_id: uuid.UUID, now: datetime) -> int:
    run = await session.scalar(
        select(SellerCampaignRun)
        .where(SellerCampaignRun.id == run_id, running_condition())
        .options(*run_details())
        .with_for_update(key_share=True)
    )
    if run is None:
        # Пока шёл проход, акцию поставили на паузу, завершили или удалили
        await session.rollback()
        return 0
    plan = await find_planned_awards(session, run)
    for planned in plan:
        # Кандидат без ИНН в план не попадает (award_planning.py)
        assert planned.candidate.inn is not None
        award = add_award(
            session,
            run.campaign,
            planned.places.id,
            planned.candidate.seller_id,
            planned.candidate.inn,
            planned.candidate.trade_point_id,
            now,
        )
        add_event(session, SellerCampaignEvent.PLACE_AWARDED, {"award_id": str(award.id)})
    await session.commit()
    return len(plan)
