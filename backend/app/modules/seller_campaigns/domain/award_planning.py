import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.seller_campaigns.domain.award_strategy import AWARD_STRATEGIES, PlaceCandidate
from app.modules.seller_campaigns.domain.campaign_award import (
    CampaignHolders,
    count_taken_places,
    find_campaign_holders,
)
from app.modules.seller_campaigns.domain.campaign_run import (
    SellerCampaignPlaces,
    SellerCampaignRun,
)

# Кому выдать места сейчас. Общее для всех стратегий правило: стратегия
# называет кандидатов по очереди, а здесь решается, хватит ли им мест.
# - Одно место в акции на аккаунт и на ИНН (во всех городах).
# - Точке без ИНН место не даётся: одно место на ИНН иначе не проверить.
# - Строка мест — сначала по направлениям кандидата в порядке списка,
#   потом «любое направление».
# Им пользуются раздача мест (features/award_places) и админка — число
# в окне «Начать раздачу»


@dataclass(frozen=True)
class PlannedAward:
    candidate: PlaceCandidate
    places: SellerCampaignPlaces


def plan_awards(
    lines: Sequence[SellerCampaignPlaces],
    taken: Mapping[uuid.UUID, int],
    candidates: Sequence[PlaceCandidate],
    holders: CampaignHolders,
) -> list[PlannedAward]:
    free = {line.id: line.places_count - taken.get(line.id, 0) for line in lines}
    lines_by_category = {line.category_id: line for line in lines}
    seller_ids = set(holders.seller_ids)
    inns = set(holders.inns)
    plan: list[PlannedAward] = []
    for candidate in candidates:
        if (
            candidate.inn is None
            or candidate.seller_id in seller_ids
            or candidate.inn in inns
        ):
            continue
        # Направления кандидата, потом «любое» (None)
        line = next(
            (
                lines_by_category[category_id]
                for category_id in (*candidate.category_ids, None)
                if category_id in lines_by_category
                and free[lines_by_category[category_id].id] > 0
            ),
            None,
        )
        if line is None:
            continue
        plan.append(PlannedAward(candidate=candidate, places=line))
        free[line.id] -= 1
        seller_ids.add(candidate.seller_id)
        inns.add(candidate.inn)
    return plan


# План для акции в городе. Строки мест и акция должны быть загружены
# (run_details). Нет свободных мест — кандидатов не ищем
async def find_planned_awards(
    session: AsyncSession, run: SellerCampaignRun
) -> list[PlannedAward]:
    taken = await count_taken_places(session, [line.id for line in run.places])
    if all(line.places_count <= taken.get(line.id, 0) for line in run.places):
        return []
    strategy = AWARD_STRATEGIES[run.campaign.award_strategy]
    candidates = await strategy.find_candidates(session, run.city_id)
    holders = await find_campaign_holders(session, run.campaign_id)
    return plan_awards(run.places, taken, candidates, holders)
