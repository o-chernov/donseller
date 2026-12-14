import uuid
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import String, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column
from uuid6 import uuid7

from app.core.database import Base
from app.core.errors import AppError, ValidationFailed
from app.core.text_input import clean_multiline, clean_single_line
from app.modules.seller_campaigns.domain.award_strategy import AwardStrategyKey
from app.modules.seller_campaigns.domain.errors import (
    AwardStrategyRequired,
    BadgeHintInvalid,
    CampaignNotFound,
    CampaignTitleInvalid,
    DeletionNotConfirmed,
    ExtraBenefitsInvalid,
    ProMonthsInvalid,
)

# Акция для продавцов: что даёт место, по какой стратегии и какими словами.
# Одна запись на все города: название и подсказку к значку меняют здесь —
# и они меняются везде (лендинг, кабинет, значок). Сколько мест в каком
# городе и идёт ли раздача — акция в городе (campaign_run.py).
# Акции для покупателей сюда не относятся: у них другие участники, правила
# и награды — будет отдельный модуль

TITLE_MIN_LENGTH = 2
TITLE_MAX_LENGTH = 40
BADGE_HINT_MIN_LENGTH = 5
BADGE_HINT_MAX_LENGTH = 160
# Что ещё даёт место: по пункту на строку
EXTRA_BENEFITS_MAX_LENGTH = 600
EXTRA_BENEFITS_MAX_LINES = 6
# Сколько месяцев Pro даёт место; 0 — акция без Pro (например, только значок)
PRO_MONTHS_MIN = 0
PRO_MONTHS_MAX = 36


class SellerCampaign(Base):
    __tablename__ = "seller_campaigns"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid7)
    # Видят все: лендинг, кабинет, значок у точки
    title: Mapped[str] = mapped_column(String(TITLE_MAX_LENGTH))
    # Подсказка к значку: при наведении, на телефоне — по нажатию
    badge_hint: Mapped[str] = mapped_column(String(BADGE_HINT_MAX_LENGTH))
    # Пункты через перевод строки; пусто — ничего, кроме Pro и значка
    extra_benefits: Mapped[str | None] = mapped_column(String(EXTRA_BENEFITS_MAX_LENGTH))
    award_strategy: Mapped[AwardStrategyKey]
    pro_months: Mapped[int]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now(), onupdate=func.now())


# Форма акции, как её прислал браузер
@dataclass(frozen=True)
class CampaignInput:
    title: str = ""
    badge_hint: str = ""
    extra_benefits: str = ""
    award_strategy: str = AwardStrategyKey.FIRST_ACTIVE_TRADE_POINTS.value
    pro_months: str = ""


@dataclass(frozen=True)
class CampaignFields:
    title: str
    badge_hint: str
    extra_benefits: str | None
    award_strategy: AwardStrategyKey
    pro_months: int


# Пункты «что ещё даёт место» списком — для лендинга, кабинета и письма
def benefit_lines(extra_benefits: str | None) -> tuple[str, ...]:
    if not extra_benefits:
        return ()
    return tuple(line for line in extra_benefits.split("\n") if line)


def _pro_months_or_none(raw_months: str) -> int | None:
    text = raw_months.strip()
    if not text.isdecimal() or len(text) > 2:
        return None
    months = int(text)
    return months if PRO_MONTHS_MIN <= months <= PRO_MONTHS_MAX else None


# Проверка формы акции: все ошибки сразу
def parse_campaign_input(raw: CampaignInput) -> CampaignFields:
    errors: list[AppError] = []

    title = clean_single_line(raw.title)
    if not TITLE_MIN_LENGTH <= len(title) <= TITLE_MAX_LENGTH:
        errors.append(CampaignTitleInvalid(min_length=TITLE_MIN_LENGTH, max_length=TITLE_MAX_LENGTH))

    badge_hint = clean_single_line(raw.badge_hint)
    if not BADGE_HINT_MIN_LENGTH <= len(badge_hint) <= BADGE_HINT_MAX_LENGTH:
        errors.append(
            BadgeHintInvalid(min_length=BADGE_HINT_MIN_LENGTH, max_length=BADGE_HINT_MAX_LENGTH)
        )

    # Пустые строки между пунктами убираем: пункт — непустая строка
    lines = [line.strip() for line in clean_multiline(raw.extra_benefits).split("\n")]
    extra_benefits = "\n".join(line for line in lines if line) or None
    if extra_benefits is not None and (
        len(extra_benefits) > EXTRA_BENEFITS_MAX_LENGTH
        or len(benefit_lines(extra_benefits)) > EXTRA_BENEFITS_MAX_LINES
    ):
        errors.append(
            ExtraBenefitsInvalid(
                max_length=EXTRA_BENEFITS_MAX_LENGTH, max_lines=EXTRA_BENEFITS_MAX_LINES
            )
        )

    award_strategy: AwardStrategyKey | None = None
    try:
        award_strategy = AwardStrategyKey(raw.award_strategy)
    except ValueError:
        errors.append(AwardStrategyRequired())

    pro_months = _pro_months_or_none(raw.pro_months)
    if pro_months is None:
        errors.append(ProMonthsInvalid(min_months=PRO_MONTHS_MIN, max_months=PRO_MONTHS_MAX))

    if errors or award_strategy is None or pro_months is None:
        raise ValidationFailed(errors)
    return CampaignFields(
        title=title,
        badge_hint=badge_hint,
        extra_benefits=extra_benefits,
        award_strategy=award_strategy,
        pro_months=pro_months,
    )


def apply_campaign_fields(campaign: SellerCampaign, fields: CampaignFields) -> None:
    campaign.title = fields.title
    campaign.badge_hint = fields.badge_hint
    campaign.extra_benefits = fields.extra_benefits
    campaign.award_strategy = fields.award_strategy
    campaign.pro_months = fields.pro_months


# Новая акция. Коммитит вызвавший сервис
def add_campaign(session: AsyncSession, fields: CampaignFields) -> SellerCampaign:
    campaign = SellerCampaign(id=uuid7())
    apply_campaign_fields(campaign, fields)
    session.add(campaign)
    return campaign


# Форма правки, заполненная из акции
def campaign_input_from(campaign: SellerCampaign) -> CampaignInput:
    return CampaignInput(
        title=campaign.title,
        badge_hint=campaign.badge_hint,
        extra_benefits=campaign.extra_benefits or "",
        award_strategy=campaign.award_strategy,
        pro_months=str(campaign.pro_months),
    )


# Акция по id. Нет акции или кривой id из адреса (None) — «акция не найдена».
# for_update — FOR UPDATE: правка и удаление идут по очереди.
# for_key_share — FOR KEY SHARE: пока к акции подключают город, её не удалят,
# а начатое удаление подключение дождётся и получит «акция не найдена».
# Порядок блокировок у всех действий один: акция в городе, потом акция
# (campaign_run.py) — иначе раздача мест и удаление ждали бы друг друга
async def find_campaign(
    session: AsyncSession,
    campaign_id: uuid.UUID | None,
    *,
    for_update: bool = False,
    for_key_share: bool = False,
) -> SellerCampaign:
    if campaign_id is None:
        raise CampaignNotFound()
    statement = select(SellerCampaign).where(SellerCampaign.id == campaign_id)
    if for_update:
        statement = statement.with_for_update()
    elif for_key_share:
        statement = statement.with_for_update(read=True, key_share=True)
    campaign = await session.scalar(statement)
    if campaign is None:
        raise CampaignNotFound()
    return campaign


# Все акции, сначала новые
async def list_campaigns(session: AsyncSession) -> list[SellerCampaign]:
    return list(
        await session.scalars(
            select(SellerCampaign).order_by(SellerCampaign.created_at.desc(), SellerCampaign.id)
        )
    )


# Удаление стирает выданные места, поэтому его подтверждают вводом названия
# акции, как при удалении репозитория в GitHub: случайное нажатие не сотрёт
# обещанное людям
def ensure_deletion_confirmed(campaign: SellerCampaign, raw_title: str) -> None:
    if clean_single_line(raw_title) != campaign.title:
        raise DeletionNotConfirmed()
