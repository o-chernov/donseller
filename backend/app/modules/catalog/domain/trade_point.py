import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime
from enum import StrEnum
from typing import Any

from sqlalchemy import Column, ForeignKey, String, Table, func, select
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column, relationship, selectinload
from sqlalchemy.sql.base import ExecutableOption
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
    ModerationItemChanged,
    OpeningHoursEmpty,
    OpeningHoursNoteTooLong,
    PaymentMethodInvalid,
    TradePointCategoriesInvalid,
    TradePointDescriptionInvalid,
    TradePointKindRequired,
    TradePointLimitReached,
    TradePointNameInvalid,
    TradePointNotApproved,
    TradePointNotFound,
    TradePointSlugTaken,
)
from app.modules.catalog.domain.item_condition import ItemCondition, parse_condition
from app.modules.catalog.domain.legal_status import (
    INN_MAX_LENGTH,
    LegalStatus,
    parse_inn,
    parse_legal_status,
)
from app.modules.catalog.domain.moderation import (
    AVATAR_CONTENT_KEY,
    PHOTOS_CONTENT_KEY,
    ModeratedContent,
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
from app.modules.catalog.domain.photo_set import (
    PhotoLimits,
    arrange_photo_links,
    editable_photo_ids,
    moderated_photo_ids,
    parse_avatar_photo_id,
    parse_photo_ids,
    photo_order,
)
from app.modules.catalog.domain.product_category import ProductCategory, find_categories
from app.modules.catalog.domain.trade_point_photo import TradePointPhoto
from app.modules.catalog.domain.trade_point_slug import SLUG_MAX_LENGTH, parse_slug
from app.modules.cities.domain.city import City, connected_city_condition, is_city_connected
from app.modules.photos.domain.photo import Photo

# Торговая точка продавца: магазин, место на рынке или «без точки, из дома».
# В интерфейсе — «точка», у продавца — «Моя точка». Создаёт и правит её
# сценарий продавца, одобряет — админ, позже ИИ; правила — здесь

NAME_MIN_LENGTH = 2
NAME_MAX_LENGTH = 80
ADDRESS_MAX_LENGTH = 200
LOCATION_DETAILS_MAX_LENGTH = 100
OPENING_HOURS_NOTE_MAX_LENGTH = 200
# Описание обязательно: без нижней границы прошло бы и «.»
DESCRIPTION_MIN_LENGTH = 20
DESCRIPTION_MAX_LENGTH = 1000
# Направления — что точка продаёт в основном. Если отметить всё подряд,
# проверяющему это ничего не скажет
MIN_CATEGORIES = 1
MAX_CATEGORIES = 3


class TradePointKind(StrEnum):
    STORE = "store"
    MARKET_STALL = "market_stall"
    # Продавец без своего места: торгует из дома
    HOME_BASED = "home_based"


# Без своего места адрес можно не указывать: не все хотят показывать
# домашний адрес
KINDS_WITH_OPTIONAL_ADDRESS = frozenset({TradePointKind.HOME_BASED})
# И фото точки тоже: показывать было бы нечего, кроме своего дома
KINDS_WITH_OPTIONAL_PHOTOS = frozenset({TradePointKind.HOME_BASED})


class PaymentMethod(StrEnum):
    CASH = "cash"
    CARD = "card"
    TRANSFER = "transfer"


# Направления точки: связь многие ко многим с категориями товаров.
# Строки связи удаляет база вместе с точкой — в том числе когда точку
# удаляет каскад от пользователя
trade_point_categories = Table(
    "trade_point_categories",
    Base.metadata,
    Column(
        "trade_point_id",
        ForeignKey("trade_points.id", ondelete="CASCADE"),
        primary_key=True,
    ),
    Column("category_id", ForeignKey("product_categories.id"), primary_key=True),
)


class TradePoint(Base):
    __tablename__ = "trade_points"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid7)
    # Индекс — для «точки этого продавца» и подсчёта их по тарифу
    seller_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    name: Mapped[str] = mapped_column(String(NAME_MAX_LENGTH))
    # Ссылка на точку: donseller.ru/<slug>, правила — trade_point_slug.py.
    # UNIQUE — от двух продавцов, одновременно сохраняющих одну ссылку
    slug: Mapped[str] = mapped_column(String(SLUG_MAX_LENGTH), unique=True)
    # Какие товары продаёт: новые или б/у. Принимаются только новые
    goods_condition: Mapped[ItemCondition]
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
    # Описание, статус продавца и ИНН пусты только у точек, созданных раньше
    # этих правил: при сохранении формы они обязательны
    description: Mapped[str | None] = mapped_column(String(DESCRIPTION_MAX_LENGTH))
    legal_status: Mapped[LegalStatus | None]
    inn: Mapped[str | None] = mapped_column(String(INN_MAX_LENGTH))
    # None у старых точек — показывать первое фото. Флаг не входит в снимок модерации.
    cover_enabled: Mapped[bool | None]
    # Аватарка — по желанию. Без каскада: база не даст стереть фото, пока оно
    # стоит аватаркой. Индекс — уборка ищет, используется ли фото
    avatar_photo_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("photos.id"), index=True)
    moderation_status: Mapped[ModerationStatus]
    # Без значения по умолчанию: запись, не прошедшая send_to_moderation,
    # не попадёт в базу
    moderation_requested_at: Mapped[datetime]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now(), onupdate=func.now())

    # Направления, фото, аватарка и город. lazy="raise": загружаются явно
    # (with_details=True или trade_point_details) только там, где нужны, —
    # забытая загрузка падает в тестах, а не делает тихий запрос.
    # passive_deletes: при удалении точки строки связи удаляет база

    # Направления, в порядке списка категорий
    categories: Mapped[list[ProductCategory]] = relationship(
        secondary=trade_point_categories,
        lazy="raise",
        order_by=ProductCategory.position,
        passive_deletes=True,
    )
    # Фото по порядку, первое — главное. Убранное из списка удаляется
    # из таблицы (delete-orphan)
    photo_links: Mapped[list[TradePointPhoto]] = relationship(
        lazy="raise",
        order_by=TradePointPhoto.position,
        cascade="all, delete-orphan",
        passive_deletes=True,
    )
    avatar: Mapped[Photo | None] = relationship(lazy="raise")
    # Город: от его этапа зависит, проверяют ли точку и видна ли она
    city: Mapped[City] = relationship(lazy="raise")

    @property
    def show_cover(self) -> bool:
        return self.cover_enabled is not False


# Загрузить вместе с точками всё, что показывают и проверяют: направления,
# фото, аватарку и город. Своими запросами, а не соединением: с соединением
# PostgreSQL не дал бы заблокировать строку точки (FOR UPDATE), а город
# заблокировался бы вместе с ней
def trade_point_details() -> tuple[ExecutableOption, ...]:
    return (
        selectinload(TradePoint.categories),
        selectinload(TradePoint.photo_links).joinedload(TradePointPhoto.photo, innerjoin=True),
        selectinload(TradePoint.avatar),
        selectinload(TradePoint.city),
    )


# Форма точки, как её прислал браузер: всё строками. Её же получает
# форма правки, заполненная из точки (trade_point_input_from)
@dataclass(frozen=True)
class TradePointInput:
    # Id загруженной аватарки или пусто
    avatar_photo_id: str = ""
    # Id загруженных фото по порядку
    photo_ids: tuple[str, ...] = ()
    name: str = ""
    slug: str = ""
    goods_condition: str = ""
    category_ids: tuple[str, ...] = ()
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
    legal_status: str = ""
    inn: str = ""


# Проверенные поля точки
@dataclass(frozen=True)
class TradePointFields:
    # Аватарка и фото: id из формы. Свои ли они, проверяет сервис
    # (find_avatar_to_place, find_photos_to_place)
    avatar_photo_id: uuid.UUID | None
    photo_ids: tuple[uuid.UUID, ...]
    name: str
    slug: str
    goods_condition: ItemCondition
    # Направления: id из формы, без повторов. Есть ли они в справочнике,
    # проверяет сервис (find_trade_point_categories)
    category_ids: tuple[uuid.UUID, ...]
    kind: TradePointKind
    city_id: uuid.UUID
    address: str | None
    location_details: str | None
    opening_hours: WeeklyHours
    opening_hours_note: str | None
    payment_methods: tuple[PaymentMethod, ...]
    description: str
    legal_status: LegalStatus
    inn: str


def _optional_text(value: str, max_length: int, error: AppError, errors: list[AppError]) -> str | None:
    text = value or None
    if text is not None and len(text) > max_length:
        errors.append(error)
    return text


# Направления из формы: id без повторов, от MIN до MAX. Кривой id — та же
# ошибка: продавец выбирает из списка, и действие у него одно
def _parse_category_ids(raw_category_ids: Sequence[str], errors: list[AppError]) -> tuple[uuid.UUID, ...]:
    category_ids: list[uuid.UUID] = []
    for raw_category_id in raw_category_ids:
        category_id = parse_uuid(raw_category_id)
        if category_id is None:
            errors.append(_categories_invalid())
            return ()
        if category_id not in category_ids:
            category_ids.append(category_id)
    if not MIN_CATEGORIES <= len(category_ids) <= MAX_CATEGORIES:
        errors.append(_categories_invalid())
    return tuple(category_ids)


def _categories_invalid() -> TradePointCategoriesInvalid:
    return TradePointCategoriesInvalid(min_count=MIN_CATEGORIES, max_count=MAX_CATEGORIES)


# Проверка формы точки: все ошибки сразу, чтобы человек исправил их за один раз.
# Город, направления и фото здесь проверяются только как формат id и число —
# есть ли они, проверяет сервис (find_trade_point_city, find_trade_point_categories,
# find_photos_to_place). Свободна ли ссылка — тоже сервис (ensure_slug_free).
# photo_limits — сколько фото нужно и можно
def parse_trade_point_input(raw: TradePointInput, photo_limits: PhotoLimits) -> TradePointFields:
    errors: list[AppError] = []

    avatar_photo_id = parse_avatar_photo_id(raw.avatar_photo_id, errors)

    name = clean_single_line(raw.name)
    if not NAME_MIN_LENGTH <= len(name) <= NAME_MAX_LENGTH:
        errors.append(TradePointNameInvalid(min_length=NAME_MIN_LENGTH, max_length=NAME_MAX_LENGTH))

    slug = ""
    try:
        slug = parse_slug(raw.slug)
    except AppError as error:
        errors.append(error)

    goods_condition: ItemCondition | None = None
    try:
        goods_condition = parse_condition(raw.goods_condition)
    except AppError as error:
        errors.append(error)

    category_ids = _parse_category_ids(raw.category_ids, errors)

    kind: TradePointKind | None = None
    try:
        kind = TradePointKind(raw.kind)
    except ValueError:
        errors.append(TradePointKindRequired())

    # Тип ещё не выбран — обязательны ли фото, пока неизвестно
    if kind is None or kind in KINDS_WITH_OPTIONAL_PHOTOS:
        photo_limits = replace(photo_limits, min_count=0)
    photo_ids = parse_photo_ids(raw.photo_ids, photo_limits, errors)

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

    description = clean_multiline(raw.description)
    if not DESCRIPTION_MIN_LENGTH <= len(description) <= DESCRIPTION_MAX_LENGTH:
        errors.append(
            TradePointDescriptionInvalid(
                min_length=DESCRIPTION_MIN_LENGTH, max_length=DESCRIPTION_MAX_LENGTH
            )
        )

    legal_status: LegalStatus | None = None
    try:
        legal_status = parse_legal_status(raw.legal_status)
    except AppError as error:
        errors.append(error)

    inn = ""
    try:
        inn = parse_inn(raw.inn, legal_status)
    except AppError as error:
        errors.append(error)

    if (
        errors
        or goods_condition is None
        or kind is None
        or city_id is None
        or opening_hours is None
        or legal_status is None
    ):
        raise ValidationFailed(errors)
    return TradePointFields(
        avatar_photo_id=avatar_photo_id,
        photo_ids=photo_ids,
        name=name,
        slug=slug,
        goods_condition=goods_condition,
        category_ids=category_ids,
        kind=kind,
        city_id=city_id,
        address=address,
        location_details=location_details,
        opening_hours=opening_hours,
        opening_hours_note=opening_hours_note,
        # Порядок — как в списке способов, повторы убраны
        payment_methods=tuple(method for method in PaymentMethod if method in payment_methods),
        description=description,
        legal_status=legal_status,
        inn=inn,
    )


# Форма правки, заполненная из точки. Направления и фото должны быть загружены
# (with_details=True)
def trade_point_input_from(trade_point: TradePoint) -> TradePointInput:
    return TradePointInput(
        avatar_photo_id=(
            str(trade_point.avatar.id)
            if trade_point.avatar is not None and trade_point.avatar.withdrawn_at is None else ""
        ),
        photo_ids=editable_photo_ids(trade_point.photo_links),
        name=trade_point.name,
        slug=trade_point.slug,
        goods_condition=trade_point.goods_condition,
        category_ids=tuple(str(category.id) for category in trade_point.categories),
        kind=trade_point.kind,
        city_id=str(trade_point.city_id),
        address=trade_point.address or "",
        location_details=trade_point.location_details or "",
        opening_hours=WeeklyHours.from_json(trade_point.opening_hours).to_input(),
        opening_hours_note=trade_point.opening_hours_note or "",
        payment_methods=tuple(trade_point.payment_methods),
        description=trade_point.description or "",
        legal_status=trade_point.legal_status or "",
        inn=trade_point.inn or "",
    )


# То, что проверяет модерация. Что из этого отправляет точку на проверку
# снова — needs_moderation_after_edit, копия уходит в журнал решений.
# Сюда входят:
# - текст: название, адрес, место, примечание, описание, ссылка;
# - направления: без этого «Мебель» после одобрения сменили бы
#   на «Продукты», и проверка профиля была бы обойдена;
# - город: от него зависят места в акциях, а адрес сверяют с городом;
# - статус продавца и ИНН: проверяющий сверяет их с ФНС;
# - фото и аватарка.
# Тип, часы и способы оплаты — значения из списков, их правка проверки
# не требует. Направления, фото и город должны быть загружены. У новой
# точки до первого сохранения города ещё нет
def trade_point_moderated_content(trade_point: TradePoint) -> ModeratedContent:
    return {
        "name": trade_point.name,
        "slug": trade_point.slug,
        "address": trade_point.address,
        "location_details": trade_point.location_details,
        "opening_hours_note": trade_point.opening_hours_note,
        "description": trade_point.description,
        "categories": ", ".join(category.name for category in trade_point.categories) or None,
        "city": trade_point.city.name if trade_point.city is not None else None,
        "city_id": str(trade_point.city_id) if trade_point.city_id is not None else None,
        "legal_status": trade_point.legal_status,
        "inn": trade_point.inn,
        PHOTOS_CONTENT_KEY: moderated_photo_ids(trade_point.photo_links),
        AVATAR_CONTENT_KEY: (
            str(trade_point.avatar_photo_id) if trade_point.avatar_photo_id else None
        ),
    }


# Точка для решения проверки: продавец и проверяемое. Направления, фото
# и город должны быть загружены
def trade_point_moderation_subject(trade_point: TradePoint) -> ModerationSubject:
    return ModerationSubject(
        kind=ModeratedItemKind.TRADE_POINT,
        item_id=trade_point.id,
        item=trade_point,
        seller_id=trade_point.seller_id,
        content=trade_point_moderated_content(trade_point),
    )


def _assign_fields(
    trade_point: TradePoint,
    fields: TradePointFields,
    city: City,
    categories: list[ProductCategory],
    photos: Sequence[Photo],
    avatar: Photo | None,
) -> None:
    trade_point.photo_links = arrange_photo_links(
        trade_point.photo_links, photos, TradePointPhoto
    )
    # И связь, и id: по id считается проверяемое, а SQLAlchemy заполнил бы
    # его только при записи в базу
    trade_point.avatar = avatar
    trade_point.avatar_photo_id = avatar.id if avatar is not None else None
    trade_point.name = fields.name
    trade_point.slug = fields.slug
    trade_point.goods_condition = fields.goods_condition
    trade_point.categories = categories
    trade_point.kind = fields.kind
    # И связь, и id: по связи считается проверяемое (название города)
    trade_point.city = city
    trade_point.city_id = city.id
    trade_point.address = fields.address
    trade_point.location_details = fields.location_details
    trade_point.opening_hours = fields.opening_hours.to_json()
    trade_point.opening_hours_note = fields.opening_hours_note
    trade_point.payment_methods = [method.value for method in fields.payment_methods]
    trade_point.description = fields.description
    trade_point.legal_status = fields.legal_status
    trade_point.inn = fields.inn


# Новая точка — сразу «на проверке». city — город из справочника
# (find_trade_point_city), categories — направления (find_trade_point_categories),
# photos и avatar — фото из формы (find_photos_to_place, find_avatar_to_place).
# Коммитит вызвавший сервис
def add_trade_point(
    session: AsyncSession,
    seller_id: uuid.UUID,
    fields: TradePointFields,
    city: City,
    categories: list[ProductCategory],
    photos: Sequence[Photo],
    avatar: Photo | None,
    now: datetime,
) -> TradePoint:
    trade_point = TradePoint(id=uuid7(), seller_id=seller_id)
    _assign_fields(trade_point, fields, city, categories, photos, avatar)
    send_to_moderation(trade_point, now)
    session.add(trade_point)
    return trade_point


# Правка точки. Направления, фото и город точки должны быть загружены
# (with_details=True): по ним видно, изменилось ли проверяемое. Возвращает,
# ушла ли точка на проверку снова
def apply_trade_point_fields(
    trade_point: TradePoint,
    fields: TradePointFields,
    city: City,
    categories: list[ProductCategory],
    photos: Sequence[Photo],
    avatar: Photo | None,
    now: datetime,
) -> bool:
    content_before = trade_point_moderated_content(trade_point)
    order_before = photo_order(trade_point.photo_links)
    _assign_fields(trade_point, fields, city, categories, photos, avatar)
    if photo_order(trade_point.photo_links) != order_before:
        # Фото — в своей таблице: строка точки сама не отметила бы правку
        trade_point.updated_at = now
    if needs_moderation_after_edit(
        trade_point, content_before, trade_point_moderated_content(trade_point)
    ):
        send_to_moderation(trade_point, now)
        return True
    return False


# Город из справочника по id из формы. Нет такого — ошибка поля «Город»
async def find_trade_point_city(session: AsyncSession, city_id: uuid.UUID) -> City:
    city = await session.get(City, city_id)
    if city is None:
        raise ValidationFailed([CityRequired()])
    return city


# Направления из справочника по id из формы, в порядке списка. Какого-то id
# нет в справочнике — ошибка поля «Направления»
async def find_trade_point_categories(
    session: AsyncSession, category_ids: Sequence[uuid.UUID]
) -> list[ProductCategory]:
    categories = await find_categories(session, category_ids)
    if len(categories) != len(set(category_ids)):
        raise ValidationFailed([_categories_invalid()])
    return categories


# Ссылка не занята другой точкой. except_trade_point_id — сама точка при
# правке. Одновременную запись двух точек с одной ссылкой ловит UNIQUE
# в базе: сервис после отката зовёт эту функцию ещё раз
async def ensure_slug_free(
    session: AsyncSession, slug: str, except_trade_point_id: uuid.UUID | None
) -> None:
    statement = select(TradePoint.id).where(TradePoint.slug == slug)
    if except_trade_point_id is not None:
        statement = statement.where(TradePoint.id != except_trade_point_id)
    if await session.scalar(statement.limit(1)) is not None:
        raise ValidationFailed([TradePointSlugTaken()])


# Удаление вместе с товарами и направлениями: их удаляет база (ON DELETE CASCADE)
async def delete_trade_point(session: AsyncSession, trade_point: TradePoint) -> None:
    await session.delete(trade_point)


# Точка продавца. Одно правило владения для всех мест: чужая, несуществующая
# и кривой id из адреса (None) дают одну и ту же ошибку. with_details —
# загрузить направления, фото и аватарку (шапка, правка)
async def find_seller_trade_point(
    session: AsyncSession,
    seller_id: uuid.UUID,
    trade_point_id: uuid.UUID | None,
    *,
    for_update: bool = False,
    with_details: bool = False,
) -> TradePoint:
    if trade_point_id is None:
        raise TradePointNotFound()
    statement = select(TradePoint).where(
        TradePoint.id == trade_point_id, TradePoint.seller_id == seller_id
    )
    if for_update:
        statement = statement.with_for_update()
    if with_details:
        statement = statement.options(*trade_point_details())
    trade_point = await session.scalar(statement)
    if trade_point is None:
        raise TradePointNotFound()
    return trade_point


# До записи решения город должен оставаться подключённым. FOR SHARE совместим
# с другими проверками, а смена этапа дождётся конца транзакции.
async def require_city_for_moderation(session: AsyncSession, city_id: uuid.UUID) -> None:
    connected = await session.scalar(
        select(City.id).where(City.id == city_id, connected_city_condition()).with_for_update(read=True)
    )
    if connected is None:
        raise ModerationItemChanged()


async def lock_trade_point_for_moderation(
    session: AsyncSession, trade_point_id: uuid.UUID | None
) -> TradePoint:
    if trade_point_id is None:
        raise TradePointNotFound()
    trade_point = await session.scalar(
        select(TradePoint)
        .where(TradePoint.id == trade_point_id)
        .options(*trade_point_details())
        .with_for_update()
    )
    if trade_point is None:
        raise TradePointNotFound()
    await require_city_for_moderation(session, trade_point.city_id)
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


# Точка ждёт, пока подключат её город: проверки нет, покупатели её не видят.
# Это не статус точки, а следствие этапа города. Город должен быть загружен
def is_waiting_for_city(trade_point: TradePoint) -> bool:
    return not is_city_connected(trade_point.city)


# Товары добавляются только к одобренной точке в подключённом городе:
# в неподключённом их некому проверять. Город должен быть загружен
def can_add_products(trade_point: TradePoint) -> bool:
    return is_approved(trade_point) and not is_waiting_for_city(trade_point)


def ensure_can_add_products(trade_point: TradePoint) -> None:
    if not can_add_products(trade_point):
        raise TradePointNotApproved()
