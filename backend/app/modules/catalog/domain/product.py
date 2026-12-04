import re
import uuid
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from enum import StrEnum

from sqlalchemy import ForeignKey, Index, Numeric, String, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column
from uuid6 import uuid7

from app.core.database import Base
from app.core.errors import AppError, ValidationFailed
from app.core.identifiers import parse_uuid
from app.core.text_input import clean_multiline, clean_single_line, search_key
from app.modules.catalog.domain.errors import (
    AvailabilityRequired,
    BrandTooLong,
    CategoryRequired,
    OriginTooLong,
    PriceInvalid,
    PriceUnitRequired,
    ProductDescriptionInvalid,
    ProductNameInvalid,
    ProductNotFound,
    VisibilityInvalid,
)
from app.modules.catalog.domain.item_condition import ItemCondition, parse_condition
from app.modules.catalog.domain.moderation import (
    ModeratedItemKind,
    ModerationStatus,
    ModerationSubject,
    needs_moderation_after_edit,
    send_to_moderation,
)
from app.modules.catalog.domain.trade_point import TradePoint

# Товар торговой точки. Три независимых состояния — три колонки: проверка
# (moderation_status), наличие (availability) и скрытие продавцом (is_hidden).
# Состояние товара (новый, б/у) и отметка маркировки — свои колонки.
# Фото, характеристики и отзывы появятся своими таблицами со ссылкой на товар

NAME_MIN_LENGTH = 2
NAME_MAX_LENGTH = 120
BRAND_MAX_LENGTH = 60
ORIGIN_MAX_LENGTH = 60
# Описание обязательно: без нижней границы прошло бы и «.»
DESCRIPTION_MIN_LENGTH = 20
DESCRIPTION_MAX_LENGTH = 3000
# Цена — в рублях с копейками. Верхняя граница — то, что помещается
# в NUMERIC(12, 2) с запасом на восемь разрядов рублей
MIN_PRICE = Decimal("0.01")
MAX_PRICE = Decimal("99999999.99")
# Цена из формы: «12500», «1200,50», «1200.50»; пробелы между разрядами
# убираются заранее. «1,234» не проходит: непонятно, разряды это или копейки
_PRICE_PATTERN = re.compile(r"\d{1,8}([.,]\d{1,2})?")
_SPACES_IN_NUMBER = str.maketrans("", "", "   ")


# Единица, за которую указана цена. Порядок — как в списке выбора: сначала
# штучное, весовое — ниже. Названия для людей — в catalog_names.html
class PriceUnit(StrEnum):
    PIECE = "piece"
    SET = "set"
    PAIR = "pair"
    PACK = "pack"
    METER = "meter"
    SQUARE_METER = "square_meter"
    KILOGRAM = "kilogram"
    HUNDRED_GRAMS = "hundred_grams"
    LITER = "liter"
    BUNCH = "bunch"


DEFAULT_PRICE_UNIT = PriceUnit.PIECE


class Availability(StrEnum):
    IN_STOCK = "in_stock"
    OUT_OF_STOCK = "out_of_stock"


# Видимость в форме быстрых действий и в фильтре: показан или скрыт продавцом
class Visibility(StrEnum):
    SHOWN = "shown"
    HIDDEN = "hidden"


class Product(Base):
    __tablename__ = "products"
    # Товары точки «сначала новые»; это же индекс по внешнему ключу:
    # удаление точки быстро находит её товары
    __table_args__ = (
        Index("ix_products_trade_point_id_created_at", "trade_point_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid7)
    trade_point_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("trade_points.id", ondelete="CASCADE")
    )
    category_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("product_categories.id"))
    name: Mapped[str] = mapped_column(String(NAME_MAX_LENGTH))
    # Название для поиска (core/text_input.search_key). Без предела длины:
    # нижний регистр может удлинить строку («ß» → «ss»)
    search_key: Mapped[str]
    # Пусто только у товаров, созданных раньше правила «описание обязательно»
    description: Mapped[str | None] = mapped_column(String(DESCRIPTION_MAX_LENGTH))
    brand: Mapped[str | None] = mapped_column(String(BRAND_MAX_LENGTH))
    # Страна-изготовитель, свободным текстом. Имя колонки прежнее: ключ origin
    # записан в копиях журнала проверок
    origin: Mapped[str | None] = mapped_column(String(ORIGIN_MAX_LENGTH))
    # Новый или б/у. Принимаются только новые (item_condition.py)
    condition: Mapped[ItemCondition]
    # Продавец отметил, что на товаре есть код маркировки «Честный знак».
    # Donseller код не проверяет
    has_marking_code: Mapped[bool] = mapped_column(default=False)
    price: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    price_unit: Mapped[PriceUnit]
    availability: Mapped[Availability]
    # Скрытый товар видят только продавец и админы
    is_hidden: Mapped[bool] = mapped_column(default=False)
    moderation_status: Mapped[ModerationStatus]
    # Без значения по умолчанию: запись, не прошедшая send_to_moderation,
    # не попадёт в базу
    moderation_requested_at: Mapped[datetime]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now(), onupdate=func.now())


# Форма товара, как её прислал браузер: строки и отметка маркировки. Новый
# товар — по умолчанию «новый», «шт.» и «в наличии»
@dataclass(frozen=True)
class ProductInput:
    name: str = ""
    condition: str = ItemCondition.NEW.value
    category_id: str = ""
    price: str = ""
    price_unit: str = DEFAULT_PRICE_UNIT.value
    availability: str = Availability.IN_STOCK.value
    brand: str = ""
    origin: str = ""
    description: str = ""
    has_marking_code: bool = False


# Проверенные поля товара
@dataclass(frozen=True)
class ProductFields:
    name: str
    condition: ItemCondition
    category_id: uuid.UUID
    price: Decimal
    price_unit: PriceUnit
    availability: Availability
    brand: str | None
    origin: str | None
    description: str
    has_marking_code: bool


def parse_price(raw_price: str) -> Decimal:
    text = raw_price.translate(_SPACES_IN_NUMBER)
    if not _PRICE_PATTERN.fullmatch(text):
        raise PriceInvalid(min_price=MIN_PRICE, max_price=MAX_PRICE)
    price = Decimal(text.replace(",", "."))
    if not MIN_PRICE <= price <= MAX_PRICE:
        raise PriceInvalid(min_price=MIN_PRICE, max_price=MAX_PRICE)
    return price


# Цена для поля формы: «12500», «1200,50»
def price_for_form(price: Decimal) -> str:
    rubles, _, kopecks = f"{price:.2f}".partition(".")
    return rubles if kopecks == "00" else f"{rubles},{kopecks}"


def parse_availability(raw_availability: str) -> Availability:
    try:
        return Availability(raw_availability)
    except ValueError:
        raise AvailabilityRequired() from None


def parse_visibility(raw_visibility: str) -> Visibility:
    try:
        return Visibility(raw_visibility)
    except ValueError:
        raise VisibilityInvalid() from None


def _optional_text(value: str, max_length: int, error: AppError, errors: list[AppError]) -> str | None:
    text = value or None
    if text is not None and len(text) > max_length:
        errors.append(error)
    return text


# Проверка формы товара: все ошибки сразу. Категория здесь проверяется только
# как формат id — есть ли она в справочнике, проверяет сервис
# (ensure_category_exists)
def parse_product_input(raw: ProductInput) -> ProductFields:
    errors: list[AppError] = []

    name = clean_single_line(raw.name)
    if not NAME_MIN_LENGTH <= len(name) <= NAME_MAX_LENGTH:
        errors.append(ProductNameInvalid(min_length=NAME_MIN_LENGTH, max_length=NAME_MAX_LENGTH))

    condition: ItemCondition | None = None
    try:
        condition = parse_condition(raw.condition)
    except AppError as error:
        errors.append(error)

    category_id = parse_uuid(raw.category_id)
    if category_id is None:
        errors.append(CategoryRequired())

    price: Decimal | None = None
    try:
        price = parse_price(raw.price)
    except AppError as error:
        errors.append(error)

    price_unit: PriceUnit | None = None
    try:
        price_unit = PriceUnit(raw.price_unit)
    except ValueError:
        errors.append(PriceUnitRequired())

    availability: Availability | None = None
    try:
        availability = parse_availability(raw.availability)
    except AppError as error:
        errors.append(error)

    brand = _optional_text(
        clean_single_line(raw.brand), BRAND_MAX_LENGTH, BrandTooLong(max_length=BRAND_MAX_LENGTH), errors
    )
    origin = _optional_text(
        clean_single_line(raw.origin), ORIGIN_MAX_LENGTH, OriginTooLong(max_length=ORIGIN_MAX_LENGTH), errors
    )
    description = clean_multiline(raw.description)
    if not DESCRIPTION_MIN_LENGTH <= len(description) <= DESCRIPTION_MAX_LENGTH:
        errors.append(
            ProductDescriptionInvalid(
                min_length=DESCRIPTION_MIN_LENGTH, max_length=DESCRIPTION_MAX_LENGTH
            )
        )

    if (
        errors
        or condition is None
        or category_id is None
        or price is None
        or price_unit is None
        or availability is None
    ):
        raise ValidationFailed(errors)
    return ProductFields(
        name=name,
        condition=condition,
        category_id=category_id,
        price=price,
        price_unit=price_unit,
        availability=availability,
        brand=brand,
        origin=origin,
        description=description,
        has_marking_code=raw.has_marking_code,
    )


# Форма правки, заполненная из товара
def product_input_from(product: Product) -> ProductInput:
    return ProductInput(
        name=product.name,
        condition=product.condition,
        category_id=str(product.category_id),
        price=price_for_form(product.price),
        price_unit=product.price_unit,
        availability=product.availability,
        brand=product.brand or "",
        origin=product.origin or "",
        description=product.description or "",
        has_marking_code=product.has_marking_code,
    )


# Текст, который проверяет модерация: его правка отправляет товар на проверку
# снова, а копия уходит в журнал решений. Цена, единица, наличие, категория,
# состояние, отметка маркировки и скрытие меняются без проверки
def product_moderated_content(product: Product) -> dict[str, str | None]:
    return {
        "name": product.name,
        "brand": product.brand,
        "origin": product.origin,
        "description": product.description,
    }


# Товар для решения проверки. Продавец — владелец точки товара
def product_moderation_subject(product: Product, seller_id: uuid.UUID) -> ModerationSubject:
    return ModerationSubject(
        kind=ModeratedItemKind.PRODUCT,
        item_id=product.id,
        item=product,
        seller_id=seller_id,
        content=product_moderated_content(product),
    )


def _assign_fields(product: Product, fields: ProductFields) -> None:
    product.name = fields.name
    product.search_key = search_key(fields.name)
    product.condition = fields.condition
    product.category_id = fields.category_id
    product.price = fields.price
    product.price_unit = fields.price_unit
    product.availability = fields.availability
    product.brand = fields.brand
    product.origin = fields.origin
    product.description = fields.description
    product.has_marking_code = fields.has_marking_code


# Новый товар — сразу «на проверке», не скрыт. Коммитит вызвавший сервис
def add_product(
    session: AsyncSession, trade_point_id: uuid.UUID, fields: ProductFields, now: datetime
) -> Product:
    product = Product(id=uuid7(), trade_point_id=trade_point_id, is_hidden=False)
    _assign_fields(product, fields)
    send_to_moderation(product, now)
    session.add(product)
    return product


# Правка товара. Возвращает, ушёл ли товар на проверку снова
def apply_product_fields(product: Product, fields: ProductFields, now: datetime) -> bool:
    text_before = product_moderated_content(product)
    _assign_fields(product, fields)
    if needs_moderation_after_edit(product, product_moderated_content(product) != text_before):
        send_to_moderation(product, now)
        return True
    return False


def set_availability(product: Product, availability: Availability) -> None:
    product.availability = availability


def set_visibility(product: Product, visibility: Visibility) -> None:
    product.is_hidden = visibility == Visibility.HIDDEN


async def delete_product(session: AsyncSession, product: Product) -> None:
    await session.delete(product)


# Товар внутри точки. Точку вызывающий уже проверил правилом владения
# (find_seller_trade_point); товар другой точки и кривой id дают ту же ошибку,
# что и несуществующий
async def find_point_product(
    session: AsyncSession,
    trade_point_id: uuid.UUID,
    product_id: uuid.UUID | None,
    *,
    for_update: bool = False,
) -> Product:
    if product_id is None:
        raise ProductNotFound()
    statement = select(Product).where(
        Product.id == product_id, Product.trade_point_id == trade_point_id
    )
    if for_update:
        statement = statement.with_for_update()
    product = await session.scalar(statement)
    if product is None:
        raise ProductNotFound()
    return product


# Товар по id вместе с его точкой (продавец — владелец точки), без проверки
# владельца — для проверки админом (позже ИИ). Блокируется только строка
# товара. Нет товара или кривой id (None) — «товар не найден»
async def find_product_with_trade_point(
    session: AsyncSession, product_id: uuid.UUID | None, *, for_update: bool = False
) -> tuple[Product, TradePoint]:
    if product_id is None:
        raise ProductNotFound()
    statement = (
        select(Product, TradePoint)
        .join(TradePoint, TradePoint.id == Product.trade_point_id)
        .where(Product.id == product_id)
    )
    if for_update:
        statement = statement.with_for_update(of=Product)
    row = (await session.execute(statement)).first()
    if row is None:
        raise ProductNotFound()
    product, trade_point = row
    return product, trade_point


# Сколько товаров в точке: всех или с этим статусом проверки
async def count_point_products(
    session: AsyncSession,
    trade_point_id: uuid.UUID,
    moderation_status: ModerationStatus | None = None,
) -> int:
    statement = (
        select(func.count()).select_from(Product).where(Product.trade_point_id == trade_point_id)
    )
    if moderation_status is not None:
        statement = statement.where(Product.moderation_status == moderation_status)
    return await session.scalar(statement) or 0
