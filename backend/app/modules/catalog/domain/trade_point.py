import uuid
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import Any

from sqlalchemy import ForeignKey, String, func, select
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column
from uuid6 import uuid7

from app.core.database import Base
from app.core.errors import AppError, ValidationFailed
from app.core.identifiers import parse_uuid
from app.core.text_input import clean_multiline, clean_single_line
from app.modules.catalog.domain.errors import (
    AddressRequired,
    AddressTooLong,
    CityRequired,
    LocationDetailsTooLong,
    OpeningHoursEmpty,
    OpeningHoursNoteTooLong,
    PaymentMethodInvalid,
    TradePointDescriptionTooLong,
    TradePointKindRequired,
    TradePointLimitReached,
    TradePointNameInvalid,
    TradePointNotApproved,
    TradePointNotFound,
)
from app.modules.catalog.domain.moderation import (
    ModeratedItemKind,
    ModerationStatus,
    ModerationSubject,
    is_approved,
    needs_moderation_after_edit,
    send_to_moderation,
)
from app.modules.catalog.domain.opening_hours import (
    WEEKDAYS,
    DayInput,
    WeeklyHours,
    parse_weekly_hours,
)

# Торговая точка продавца: магазин, место на рынке или «без точки, из дома».
# В интерфейсе — «точка», у продавца — «Моя точка». Создаёт и правит её
# сценарий продавца, одобряет — админ, позже ИИ; правила — здесь

NAME_MIN_LENGTH = 2
NAME_MAX_LENGTH = 80
ADDRESS_MAX_LENGTH = 200
LOCATION_DETAILS_MAX_LENGTH = 100
OPENING_HOURS_NOTE_MAX_LENGTH = 200
DESCRIPTION_MAX_LENGTH = 1000


class TradePointKind(StrEnum):
    STORE = "store"
    MARKET_STALL = "market_stall"
    # Продавец без своего места: торгует из дома
    HOME_BASED = "home_based"


# Без своего места адрес можно не указывать: не все хотят показывать
# домашний адрес
KINDS_WITH_OPTIONAL_ADDRESS = frozenset({TradePointKind.HOME_BASED})


class PaymentMethod(StrEnum):
    CASH = "cash"
    CARD = "card"
    TRANSFER = "transfer"


class TradePoint(Base):
    __tablename__ = "trade_points"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid7)
    # Индекс — для «точки этого продавца» и подсчёта их по тарифу
    seller_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    name: Mapped[str] = mapped_column(String(NAME_MAX_LENGTH))
    kind: Mapped[TradePointKind]
    city_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("cities.id"))
    # Пусто только у «без точки, из дома» — правило в parse_trade_point_input
    address: Mapped[str | None] = mapped_column(String(ADDRESS_MAX_LENGTH))
    # Место или ориентир: «ряд 3, место 15», «2 этаж, павильон 12»
    location_details: Mapped[str | None] = mapped_column(String(LOCATION_DETAILS_MAX_LENGTH))
    # Формат — в opening_hours.py. Значение всегда присваивается целиком:
    # правку внутри словаря SQLAlchemy не заметил бы
    opening_hours: Mapped[dict[str, Any]] = mapped_column(JSONB)
    opening_hours_note: Mapped[str | None] = mapped_column(String(OPENING_HOURS_NOTE_MAX_LENGTH))
    # Список значений PaymentMethod; пустой — способы оплаты не указаны
    payment_methods: Mapped[list[str]] = mapped_column(JSONB)
    description: Mapped[str | None] = mapped_column(String(DESCRIPTION_MAX_LENGTH))
    moderation_status: Mapped[ModerationStatus]
    # Без значения по умолчанию: запись, не прошедшая send_to_moderation,
    # не попадёт в базу
    moderation_requested_at: Mapped[datetime]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now(), onupdate=func.now())


# Форма точки, как её прислал браузер: всё строками. Её же получает
# форма правки, заполненная из точки (trade_point_input_from)
@dataclass(frozen=True)
class TradePointInput:
    name: str = ""
    kind: str = ""
    city_id: str = ""
    address: str = ""
    location_details: str = ""
    opening_hours: tuple[DayInput, ...] = field(
        default_factory=lambda: tuple(DayInput() for _ in WEEKDAYS)
    )
    opening_hours_note: str = ""
    payment_methods: tuple[str, ...] = ()
    description: str = ""


# Проверенные поля точки
@dataclass(frozen=True)
class TradePointFields:
    name: str
    kind: TradePointKind
    city_id: uuid.UUID
    address: str | None
    location_details: str | None
    opening_hours: WeeklyHours
    opening_hours_note: str | None
    payment_methods: tuple[PaymentMethod, ...]
    description: str | None


def _optional_text(value: str, max_length: int, error: AppError, errors: list[AppError]) -> str | None:
    text = value or None
    if text is not None and len(text) > max_length:
        errors.append(error)
    return text


# Проверка формы точки: все ошибки сразу, чтобы человек исправил их за один раз.
# Город здесь проверяется только как формат id — есть ли он в справочнике,
# проверяет сервис (ensure_city_exists)
def parse_trade_point_input(raw: TradePointInput) -> TradePointFields:
    errors: list[AppError] = []

    name = clean_single_line(raw.name)
    if not NAME_MIN_LENGTH <= len(name) <= NAME_MAX_LENGTH:
        errors.append(TradePointNameInvalid(min_length=NAME_MIN_LENGTH, max_length=NAME_MAX_LENGTH))

    kind: TradePointKind | None = None
    try:
        kind = TradePointKind(raw.kind)
    except ValueError:
        errors.append(TradePointKindRequired())

    city_id = parse_uuid(raw.city_id)
    if city_id is None:
        errors.append(CityRequired())

    address = _optional_text(
        clean_single_line(raw.address),
        ADDRESS_MAX_LENGTH,
        AddressTooLong(max_length=ADDRESS_MAX_LENGTH),
        errors,
    )
    if address is None and kind is not None and kind not in KINDS_WITH_OPTIONAL_ADDRESS:
        errors.append(AddressRequired())

    location_details = _optional_text(
        clean_single_line(raw.location_details),
        LOCATION_DETAILS_MAX_LENGTH,
        LocationDetailsTooLong(max_length=LOCATION_DETAILS_MAX_LENGTH),
        errors,
    )
    opening_hours_note = _optional_text(
        clean_single_line(raw.opening_hours_note),
        OPENING_HOURS_NOTE_MAX_LENGTH,
        OpeningHoursNoteTooLong(max_length=OPENING_HOURS_NOTE_MAX_LENGTH),
        errors,
    )

    opening_hours: WeeklyHours | None = None
    try:
        opening_hours = parse_weekly_hours(raw.opening_hours)
    except AppError as error:
        errors.append(error)
    # Без рабочих дней точка возможна (продают по договорённости),
    # но тогда покупателю нужно примечание
    if (
        opening_hours is not None
        and not opening_hours.has_working_day()
        and opening_hours_note is None
    ):
        errors.append(OpeningHoursEmpty())

    payment_methods: list[PaymentMethod] = []
    for raw_method in raw.payment_methods:
        try:
            payment_methods.append(PaymentMethod(raw_method))
        except ValueError:
            errors.append(PaymentMethodInvalid())
            break

    description = _optional_text(
        clean_multiline(raw.description),
        DESCRIPTION_MAX_LENGTH,
        TradePointDescriptionTooLong(max_length=DESCRIPTION_MAX_LENGTH),
        errors,
    )

    if errors or kind is None or city_id is None or opening_hours is None:
        raise ValidationFailed(errors)
    return TradePointFields(
        name=name,
        kind=kind,
        city_id=city_id,
        address=address,
        location_details=location_details,
        opening_hours=opening_hours,
        opening_hours_note=opening_hours_note,
        # Порядок — как в списке способов, повторы убраны
        payment_methods=tuple(method for method in PaymentMethod if method in payment_methods),
        description=description,
    )


# Форма правки, заполненная из точки
def trade_point_input_from(trade_point: TradePoint) -> TradePointInput:
    return TradePointInput(
        name=trade_point.name,
        kind=trade_point.kind,
        city_id=str(trade_point.city_id),
        address=trade_point.address or "",
        location_details=trade_point.location_details or "",
        opening_hours=WeeklyHours.from_json(trade_point.opening_hours).to_input(),
        opening_hours_note=trade_point.opening_hours_note or "",
        payment_methods=tuple(trade_point.payment_methods),
        description=trade_point.description or "",
    )


# Текст, который проверяет модерация. Его правка отправляет точку на проверку
# снова, а копия уходит в журнал решений. Тип, город, часы и способы оплаты —
# значения из списков, их правка проверки не требует
def trade_point_moderated_content(trade_point: TradePoint) -> dict[str, str | None]:
    return {
        "name": trade_point.name,
        "address": trade_point.address,
        "location_details": trade_point.location_details,
        "opening_hours_note": trade_point.opening_hours_note,
        "description": trade_point.description,
    }


# Точка для решения проверки: продавец и проверяемый текст
def trade_point_moderation_subject(trade_point: TradePoint) -> ModerationSubject:
    return ModerationSubject(
        kind=ModeratedItemKind.TRADE_POINT,
        item_id=trade_point.id,
        item=trade_point,
        seller_id=trade_point.seller_id,
        content=trade_point_moderated_content(trade_point),
    )


def _assign_fields(trade_point: TradePoint, fields: TradePointFields) -> None:
    trade_point.name = fields.name
    trade_point.kind = fields.kind
    trade_point.city_id = fields.city_id
    trade_point.address = fields.address
    trade_point.location_details = fields.location_details
    trade_point.opening_hours = fields.opening_hours.to_json()
    trade_point.opening_hours_note = fields.opening_hours_note
    trade_point.payment_methods = [method.value for method in fields.payment_methods]
    trade_point.description = fields.description


# Новая точка — сразу «на проверке». Коммитит вызвавший сервис
def add_trade_point(
    session: AsyncSession, seller_id: uuid.UUID, fields: TradePointFields, now: datetime
) -> TradePoint:
    trade_point = TradePoint(id=uuid7(), seller_id=seller_id)
    _assign_fields(trade_point, fields)
    send_to_moderation(trade_point, now)
    session.add(trade_point)
    return trade_point


# Правка точки. Возвращает, ушла ли точка на проверку снова
def apply_trade_point_fields(
    trade_point: TradePoint, fields: TradePointFields, now: datetime
) -> bool:
    text_before = trade_point_moderated_content(trade_point)
    _assign_fields(trade_point, fields)
    if needs_moderation_after_edit(
        trade_point, trade_point_moderated_content(trade_point) != text_before
    ):
        send_to_moderation(trade_point, now)
        return True
    return False


# Удаление вместе с товарами: их удаляет база (ON DELETE CASCADE)
async def delete_trade_point(session: AsyncSession, trade_point: TradePoint) -> None:
    await session.delete(trade_point)


# Точка продавца. Одно правило владения для всех мест: чужая, несуществующая
# и кривой id из адреса (None) дают одну и ту же ошибку
async def find_seller_trade_point(
    session: AsyncSession,
    seller_id: uuid.UUID,
    trade_point_id: uuid.UUID | None,
    *,
    for_update: bool = False,
) -> TradePoint:
    if trade_point_id is None:
        raise TradePointNotFound()
    statement = select(TradePoint).where(
        TradePoint.id == trade_point_id, TradePoint.seller_id == seller_id
    )
    if for_update:
        statement = statement.with_for_update()
    trade_point = await session.scalar(statement)
    if trade_point is None:
        raise TradePointNotFound()
    return trade_point


# Точка по id без проверки владельца — для проверки админом (позже ИИ).
# Нет точки или кривой id из адреса (None) — «точка не найдена»
async def find_trade_point(
    session: AsyncSession, trade_point_id: uuid.UUID | None, *, for_update: bool = False
) -> TradePoint:
    if trade_point_id is None:
        raise TradePointNotFound()
    statement = select(TradePoint).where(TradePoint.id == trade_point_id)
    if for_update:
        statement = statement.with_for_update()
    trade_point = await session.scalar(statement)
    if trade_point is None:
        raise TradePointNotFound()
    return trade_point


async def count_seller_trade_points(session: AsyncSession, seller_id: uuid.UUID) -> int:
    return await session.scalar(
        select(func.count()).select_from(TradePoint).where(TradePoint.seller_id == seller_id)
    ) or 0


# Первая точка продавца (самая старая) или None
async def find_first_trade_point_id(session: AsyncSession, seller_id: uuid.UUID) -> uuid.UUID | None:
    return await session.scalar(
        select(TradePoint.id)
        .where(TradePoint.seller_id == seller_id)
        .order_by(TradePoint.created_at, TradePoint.id)
        .limit(1)
    )


# Можно ли открыть ещё одну точку при таком пределе тарифа
def can_open_trade_point(open_count: int, max_trade_points: int) -> bool:
    return open_count < max_trade_points


def ensure_can_open_trade_point(open_count: int, max_trade_points: int) -> None:
    if not can_open_trade_point(open_count, max_trade_points):
        raise TradePointLimitReached(max_trade_points=max_trade_points)


# Товары добавляются только к одобренной точке
def can_add_products(trade_point: TradePoint) -> bool:
    return is_approved(trade_point)


def ensure_can_add_products(trade_point: TradePoint) -> None:
    if not can_add_products(trade_point):
        raise TradePointNotApproved()
