import uuid
from collections.abc import Mapping, Sequence
from datetime import datetime
from enum import StrEnum

from sqlalchemy import ColumnElement, ForeignKey, String, UniqueConstraint, and_, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column, relationship, selectinload
from sqlalchemy.sql.base import ExecutableOption
from uuid6 import uuid7

from app.core.database import Base
from app.core.errors import AppError, ValidationFailed
from app.core.text_input import clean_multiline
from app.modules.cities.domain.city import City, is_city_connected
from app.modules.seller_campaigns.domain.campaign import SellerCampaign, find_campaign
from app.modules.seller_campaigns.domain.campaign_award import count_taken_places
from app.modules.seller_campaigns.domain.errors import (
    CampaignAlreadyInCity,
    CampaignRunNotFound,
    CampaignRunStateChanged,
    CityNotConnected,
    PauseNoteTooLong,
    PlacesBelowTaken,
    PlacesCountInvalid,
    PlacesRequired,
)

# Акция в городе: сколько мест и в каких направлениях, идёт ли раздача.
# В одном городе может идти сколько угодно акций, у каждой своё состояние.
# Состояние не хранится отдельной колонкой, а следует из дат:
# - подготовлена — места заданы, раздачи ещё нет (started_at пусто);
# - идёт — места раздаются;
# - на паузе — новые места не выдаются, занятые остаются, видно пояснение;
# - завершена — навсегда: новых мест нет, выданные остаются.
# Строка мест — «направление — сколько мест»; без направления — «любое
# направление». Акция для одного направления — одна такая строка

# Мест в одной строке — не больше: опечатка в числе не объявит
# сто тысяч мест
PLACES_COUNT_MAX = 1000
PAUSE_NOTE_MAX_LENGTH = 300


class CampaignRunState(StrEnum):
    PREPARED = "prepared"
    RUNNING = "running"
    PAUSED = "paused"
    FINISHED = "finished"


class SellerCampaignPlaces(Base):
    __tablename__ = "seller_campaign_places"
    # Одна строка на направление и одна «любое направление» (NULL): NULL тоже
    # считается значением, иначе строк «любое» могло бы стать две
    __table_args__ = (
        UniqueConstraint(
            "run_id",
            "category_id",
            name="uq_seller_campaign_places_run_id_category_id",
            postgresql_nulls_not_distinct=True,
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid7)
    run_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("seller_campaign_runs.id", ondelete="CASCADE")
    )
    # Направление; пусто — «любое направление»
    category_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("product_categories.id"))
    places_count: Mapped[int]


class SellerCampaignRun(Base):
    __tablename__ = "seller_campaign_runs"
    # Акция в городе одна: завершённую не начинают заново, а для временной
    # остановки есть пауза
    __table_args__ = (
        UniqueConstraint(
            "campaign_id", "city_id", name="uq_seller_campaign_runs_campaign_id_city_id"
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid7)
    campaign_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("seller_campaigns.id", ondelete="CASCADE")
    )
    # Индекс — акции города на его странице и на лендинге
    city_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("cities.id"), index=True)
    started_at: Mapped[datetime | None]
    paused_at: Mapped[datetime | None]
    # Пояснение к паузе для продавцов: на лендинге и в кабинете
    pause_note: Mapped[str | None] = mapped_column(String(PAUSE_NOTE_MAX_LENGTH))
    finished_at: Mapped[datetime | None]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())

    # lazy="raise": загружаются явно (run_details) только там, где нужны
    campaign: Mapped[SellerCampaign] = relationship(lazy="raise")
    # Убранная из списка строка удаляется (delete-orphan), а вместе с акцией
    # в городе строки удаляет база (passive_deletes)
    places: Mapped[list[SellerCampaignPlaces]] = relationship(
        lazy="raise", cascade="all, delete-orphan", passive_deletes=True
    )


# Загрузить вместе с акцией в городе саму акцию и строки мест
def run_details() -> tuple[ExecutableOption, ...]:
    return (selectinload(SellerCampaignRun.campaign), selectinload(SellerCampaignRun.places))


def run_state(run: SellerCampaignRun) -> CampaignRunState:
    if run.finished_at is not None:
        return CampaignRunState.FINISHED
    if run.started_at is None:
        return CampaignRunState.PREPARED
    if run.paused_at is not None:
        return CampaignRunState.PAUSED
    return CampaignRunState.RUNNING


# Места раздаются: начата, не на паузе, не завершена
def running_condition() -> ColumnElement[bool]:
    return and_(
        SellerCampaignRun.started_at.is_not(None),
        SellerCampaignRun.paused_at.is_(None),
        SellerCampaignRun.finished_at.is_(None),
    )


# Видна продавцам и покупателям: идёт или на паузе
def public_condition() -> ColumnElement[bool]:
    return and_(SellerCampaignRun.started_at.is_not(None), SellerCampaignRun.finished_at.is_(None))


# Места из формы: {id направления или None («любое направление»): строка}.
# Пусто — 0, строки нет
def parse_places(raw_places: Mapping[uuid.UUID | None, str]) -> dict[uuid.UUID | None, int]:
    places: dict[uuid.UUID | None, int] = {}
    for category_id, raw_count in raw_places.items():
        text = raw_count.strip()
        if not text:
            places[category_id] = 0
            continue
        if not text.isdecimal() or len(text) > 4 or int(text) > PLACES_COUNT_MAX:
            raise ValidationFailed([PlacesCountInvalid(max_count=PLACES_COUNT_MAX)])
        places[category_id] = int(text)
    if not any(places.values()):
        raise ValidationFailed([PlacesRequired()])
    return places


# Задать места. Меньше занятого — нельзя: обещанное продавцам не отнимается.
# taken — занято по строкам (count_taken_places), category_names — для текста
# ошибки. Завершённой акции места не меняют
def set_places(
    run: SellerCampaignRun,
    places: Mapping[uuid.UUID | None, int],
    taken: Mapping[uuid.UUID, int],
    category_names: Mapping[uuid.UUID, str],
) -> None:
    if run_state(run) == CampaignRunState.FINISHED:
        raise CampaignRunStateChanged()
    lines = {line.category_id: line for line in run.places}
    errors: list[AppError] = []
    for category_id, line in lines.items():
        line_taken = taken.get(line.id, 0)
        if places.get(category_id, 0) < line_taken:
            errors.append(
                PlacesBelowTaken(
                    category_name=category_names.get(category_id) if category_id else None,
                    taken=line_taken,
                )
            )
    if errors:
        raise ValidationFailed(errors)
    kept: list[SellerCampaignPlaces] = []
    for category_id, count in places.items():
        if count == 0:
            continue
        line = lines.get(category_id)
        if line is None:
            line = SellerCampaignPlaces(id=uuid7(), category_id=category_id, places_count=count)
        else:
            line.places_count = count
        kept.append(line)
    run.places = kept


# Подключить акцию к городу. Повтор (двойное нажатие, форма со старой
# страницы) — правка мест той же незавершённой акции. Строку города вызывающий
# заблокировал (find_city с for_update): два подключения одной акции идут
# по очереди. Порядок блокировок — как у раздачи и удаления: акция в городе
# (FOR NO KEY UPDATE — занятое считается после раздачи), потом акция
# (FOR KEY SHARE — удаление подключение дождётся)
async def connect_run(
    session: AsyncSession,
    campaign_id: uuid.UUID,
    city: City,
    places: Mapping[uuid.UUID | None, int],
    category_names: Mapping[uuid.UUID, str],
) -> SellerCampaignRun:
    run = await session.scalar(
        select(SellerCampaignRun)
        .where(SellerCampaignRun.campaign_id == campaign_id, SellerCampaignRun.city_id == city.id)
        .options(*run_details())
        .with_for_update(key_share=True)
    )
    campaign = await find_campaign(session, campaign_id, for_key_share=True)
    if run is not None:
        if run_state(run) == CampaignRunState.FINISHED:
            raise CampaignAlreadyInCity()
        taken = await count_taken_places(session, [line.id for line in run.places])
        set_places(run, places, taken, category_names)
        return run
    run = SellerCampaignRun(id=uuid7(), campaign_id=campaign.id, city_id=city.id, places=[])
    set_places(run, places, {}, category_names)
    session.add(run)
    return run


# Акция в городе по id. Чужой город, нет такой или кривой id — «не найдена».
# for_update — FOR NO KEY UPDATE: правки, пауза и раздача мест идут по очереди
async def find_city_run(
    session: AsyncSession,
    city_id: uuid.UUID,
    run_id: uuid.UUID | None,
    *,
    for_update: bool = False,
) -> SellerCampaignRun:
    if run_id is None:
        raise CampaignRunNotFound()
    statement = (
        select(SellerCampaignRun)
        .where(SellerCampaignRun.id == run_id, SellerCampaignRun.city_id == city_id)
        .options(*run_details())
    )
    if for_update:
        statement = statement.with_for_update(key_share=True)
    run = await session.scalar(statement)
    if run is None:
        raise CampaignRunNotFound()
    return run


# Действия админа. Повтор того же (двойное нажатие) ничего не меняет,
# действие не к своему состоянию — «посмотрите страницу ещё раз»


# Начать раздачу — только в подключённом городе
def start_run(run: SellerCampaignRun, city: City, now: datetime) -> None:
    state = run_state(run)
    if state in (CampaignRunState.RUNNING, CampaignRunState.PAUSED):
        return
    if state == CampaignRunState.FINISHED:
        raise CampaignRunStateChanged()
    if not is_city_connected(city):
        raise CityNotConnected()
    run.started_at = now


def parse_pause_note(raw_note: str) -> str | None:
    note = clean_multiline(raw_note) or None
    if note is not None and len(note) > PAUSE_NOTE_MAX_LENGTH:
        raise ValidationFailed([PauseNoteTooLong(max_length=PAUSE_NOTE_MAX_LENGTH)])
    return note


# Пауза с пояснением. Уже на паузе — ничего не меняется: форма со старой
# страницы или двойное нажатие не сотрут пояснение, которое продавцы уже видят
def pause_run(run: SellerCampaignRun, note: str | None, now: datetime) -> None:
    state = run_state(run)
    if state == CampaignRunState.PAUSED:
        return
    if state != CampaignRunState.RUNNING:
        raise CampaignRunStateChanged()
    run.paused_at = now
    run.pause_note = note


# Изменить пояснение к паузе — отдельной кнопкой, только на паузе. Пустое —
# пояснения нет, остаётся «Раздача мест приостановлена»
def change_pause_note(run: SellerCampaignRun, note: str | None) -> None:
    if run_state(run) != CampaignRunState.PAUSED:
        raise CampaignRunStateChanged()
    run.pause_note = note


def continue_run(run: SellerCampaignRun) -> None:
    state = run_state(run)
    if state == CampaignRunState.RUNNING:
        return
    if state != CampaignRunState.PAUSED:
        raise CampaignRunStateChanged()
    run.paused_at = None
    run.pause_note = None


# Завершить — навсегда. Не начатую не завершают, а убирают из города
def finish_run(run: SellerCampaignRun, now: datetime) -> None:
    state = run_state(run)
    if state == CampaignRunState.FINISHED:
        return
    if state == CampaignRunState.PREPARED:
        raise CampaignRunStateChanged()
    run.finished_at = now
    run.paused_at = None
    run.pause_note = None


# Убрать из города акцию, раздача которой не начиналась: мест у неё нет
async def remove_prepared_run(session: AsyncSession, run: SellerCampaignRun) -> None:
    if run_state(run) != CampaignRunState.PREPARED:
        raise CampaignRunStateChanged()
    await session.delete(run)


# Строки мест по порядку: направления — как в списке категорий, «любое
# направление» — последней. category_positions — {id категории: место в списке}
def ordered_places(
    lines: Sequence[SellerCampaignPlaces], category_positions: Mapping[uuid.UUID, int]
) -> list[SellerCampaignPlaces]:
    return sorted(
        lines,
        key=lambda line: (
            line.category_id is None,
            category_positions.get(line.category_id, 0) if line.category_id else 0,
        ),
    )
