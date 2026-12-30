"""Сценарии второго мнения в разделе проверки. Статусы товара здесь не меняются."""

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import and_, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.ai_models import PROFILES, ModelKey, Provider
from app.modules.catalog.domain.moderation import ModeratedItemKind, ModerationVerdict, ModeratorKind
from app.modules.catalog.domain.moderation_decision import ModerationDecision
from app.modules.catalog.domain.opinion_settings import (
    InvalidOpinionSettings,
    OpinionUnavailable,
    ReviewModels,
    opinion_settings,
)
from app.modules.catalog.domain.product import Product
from app.modules.catalog.domain.product_opinion import (
    OpinionState,
    OpinionUsage,
    ProductOpinion,
    opinion_usage,
    photo_order_tag,
    request_opinion,
)
from app.modules.catalog.domain.product_reviewer import RULES_VERSION, Recommendation, ReviewSignal, SignalReason


@dataclass(frozen=True)
class ReviewChoice:
    model: ModelKey
    provider: Provider
    label: str
    ready: bool


@dataclass(frozen=True)
class Comparison:
    agreed: int
    missed: int
    false_alarm: int
    uncertain: int


@dataclass(frozen=True)
class OpinionView:
    state: OpinionState
    recommendation: Recommendation | None = None
    signals: tuple[ReviewSignal, ...] = ()


@dataclass(frozen=True)
class OpinionPanel:
    version: int
    rules: int
    enabled: bool
    selected: ReviewChoice
    options: tuple[ReviewChoice, ...]
    limit: int
    usage: OpinionUsage
    comparison: Comparison
    results: dict[uuid.UUID, OpinionView]


async def _comparison(session: AsyncSession, model: ModelKey, version: int) -> Comparison:
    """Сравниваем с журналом по конкретной версии, без второй копии решения человека."""
    comparisons = await session.execute(
        select(ProductOpinion.recommendation, ModerationDecision.verdict, func.count())
        .join(ModerationDecision, and_(
            ModerationDecision.item_kind == ModeratedItemKind.PRODUCT,
            ModerationDecision.item_id == ProductOpinion.product_id,
            ModerationDecision.moderation_requested_at == ProductOpinion.submitted_at,
            ModerationDecision.moderator_kind == ModeratorKind.ADMIN,
        ))
        .where(
            ProductOpinion.state == OpinionState.READY, ProductOpinion.rules_version == RULES_VERSION,
            ProductOpinion.model == model, ProductOpinion.profile_version == version,
        )
        .group_by(ProductOpinion.recommendation, ModerationDecision.verdict)
    )
    agreed = missed = false_alarm = uncertain = 0
    for recommendation, verdict, count in comparisons:
        if recommendation == Recommendation.UNCERTAIN:
            uncertain += count
        elif recommendation == Recommendation.CLEAR and verdict == ModerationVerdict.REJECTED:
            missed += count
        elif recommendation == Recommendation.RISK and verdict == ModerationVerdict.APPROVED:
            false_alarm += count
        else:
            agreed += count
    return Comparison(agreed, missed, false_alarm, uncertain)


def _view(job: ProductOpinion, product: Product, now: datetime) -> OpinionView:
    if (
        job.photo_order != photo_order_tag(product)
        or any(link.photo.withdrawn_at or link.photo.review_requested_at for link in product.photo_links)
    ):
        return OpinionView(OpinionState.STALE)
    return OpinionView(
        job.state_at(now), job.recommendation,
        tuple(ReviewSignal(SignalReason(item["reason"]), item["target"], item["index"]) for item in job.signals or []),
    )


async def opinion_panel(
    session: AsyncSession, products: list[Product], models: ReviewModels,
) -> OpinionPanel:
    """Загрузить только мнения для показанной порции, без отдельного запроса на каждый товар."""
    settings = await opinion_settings(session)
    profile = next(option for option in PROFILES if option.key == settings.model)
    options = tuple(ReviewChoice(p.key, p.provider, p.label, p.key in models.ready) for p in PROFILES)
    now = datetime.now(UTC)
    results = {}
    if products and settings.enabled:
        current = {item.id: item for item in products}
        jobs = await session.scalars(
            select(ProductOpinion).where(
                ProductOpinion.product_id.in_(current), ProductOpinion.rules_version == RULES_VERSION,
                ProductOpinion.submitted_at.in_([item.moderation_requested_at for item in products]),
            )
        )
        for job in jobs:
            product = current[job.product_id]
            if product.moderation_requested_at != job.submitted_at:
                continue
            if (job.model, job.profile_version) != (profile.key, profile.version):
                results[product.id] = OpinionView(OpinionState.STALE)
            else:
                results[product.id] = _view(job, product, now)
    return OpinionPanel(
        settings.version, RULES_VERSION, settings.enabled,
        next(item for item in options if item.model == settings.model), options,
        settings.daily_limit, await opinion_usage(session, now),
        await _comparison(session, profile.key, profile.version), results,
    )


def _integer(value: str) -> int:
    if not (value.isascii() and value.isdecimal() and len(value) <= 10 and int(value) <= 2_147_483_647):
        raise InvalidOpinionSettings()
    return int(value)


async def save_opinion_settings(
    session: AsyncSession, models: ReviewModels, *, version: str, enabled: str,
    provider: str, model: str, daily_limit: str,
) -> None:
    """Доступна только ручная проверка с подсказкой. Не принимать адрес и секрет из формы."""
    limit = _integer(daily_limit)
    option = next((p for p in PROFILES if p.provider == provider and p.key == model), None)
    if not option or enabled not in ("", "on") or (enabled and not limit):
        raise InvalidOpinionSettings()
    settings = await opinion_settings(session, lock=True)
    if settings.version != _integer(version) or (enabled and option.key not in models.ready):
        raise OpinionUnavailable()
    new_values = bool(enabled), option.key, limit
    if (settings.enabled, settings.model, settings.daily_limit) != new_values:
        settings.enabled, settings.model, settings.daily_limit = new_values
        settings.version += 1
    await session.commit()


async def ask_for_opinion(
    session: AsyncSession, product_id: uuid.UUID | None, requested_at: datetime, version: str, models: ReviewModels,
) -> None:
    await request_opinion(session, product_id, requested_at, _integer(version), models)
    await session.commit()
