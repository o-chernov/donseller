import uuid
from collections.abc import Iterable
from dataclasses import dataclass
from itertools import islice
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.csrf import CsrfTokenInvalid
from app.core.errors import AppError
from app.core.form_values import FormValues, form_text, form_texts
from app.core.identifiers import parse_uuid
from app.modules.auth.domain.errors import ActiveAccountRequired, LoginRequired
from app.modules.catalog.domain.errors import PhotosRequired, TooManyPhotos
from app.modules.catalog.domain.item_condition import ACCEPTED_CONDITIONS, ItemCondition
from app.modules.catalog.domain.legal_status import LegalStatus
from app.modules.catalog.domain.opening_hours import WEEKDAYS, DayInput
from app.modules.catalog.domain.photo_set import PhotoLimits
from app.modules.catalog.domain.product import Availability, PriceUnit, ProductInput
from app.modules.catalog.domain.trade_point import (
    KINDS_WITH_OPTIONAL_ADDRESS,
    KINDS_WITH_OPTIONAL_PHOTOS,
    MAX_CATEGORIES,
    MIN_CATEGORIES,
    PaymentMethod,
    TradePointInput,
    TradePointKind,
)
from app.modules.photos.domain.errors import (
    PhotoFileUnreadable,
    PhotosTemporarilyUnavailable,
    PhotoTooSmall,
    PhotoUploadLimitReached,
)
from app.modules.photos.domain.photo import PHOTO_MAX_SIDES, PhotoSize, own_published_photo_ids, photo_url
from app.modules.photos.domain.photo_intake import MIN_SHORT_SIDE, photo_file_too_large
from app.modules.seller_app.domain.errors import EmailNotConfirmed

# Поля HTML-форм раздела «Моя точка» → простые данные для сервисов и обратно:
# что нужно форме, чтобы показать себя. Имена полей — деталь страниц, поэтому
# перевод здесь, а не в домене. Значения формы читает core/form_values.py


# Варианты выбора в формах — в порядке значений StrEnum. Шаблоны берут
# отсюда, а не перечисляют сами: новое значение сразу появится в форме.
# blocked_conditions — состояния, которые форма показывает, но сохранить
# с ними нельзя (б/у): при выборе — объяснение вместо кнопки
def _condition_choices() -> dict[str, Any]:
    return {
        "conditions": tuple(ItemCondition),
        "blocked_conditions": tuple(
            condition for condition in ItemCondition if condition not in ACCEPTED_CONDITIONS
        ),
    }


def trade_point_form_choices() -> dict[str, Any]:
    return {
        **_condition_choices(),
        "trade_point_kinds": tuple(TradePointKind),
        "kinds_with_optional_address": tuple(KINDS_WITH_OPTIONAL_ADDRESS),
        "kinds_with_optional_photos": tuple(KINDS_WITH_OPTIONAL_PHOTOS),
        "payment_methods": tuple(PaymentMethod),
        "weekdays": WEEKDAYS,
        "min_categories": MIN_CATEGORIES,
        "max_categories": MAX_CATEGORIES,
        "legal_statuses": tuple(LegalStatus),
    }


def product_form_choices() -> dict[str, Any]:
    return {
        **_condition_choices(),
        "price_units": tuple(PriceUnit),
        "availabilities": tuple(Availability),
    }


# Фото в форме: загруженное фото — плитка и скрытое поле с id


# Сколько плиток показать. Форму могли подделать и прислать тысячи id:
# сохранить столько нельзя, и рисовать незачем
MAX_PHOTO_TILES = 20

# Сторона аватарки: её вырезает окно на странице, сервер проверяет,
# что это квадрат
AVATAR_SIDE = 512
# Из какой картинки её можно вырезать. Логотип бывает небольшим, а показываем
# аватарку мелко, поэтому предел мягче, чем у фото товара
AVATAR_SOURCE_MIN_SIDE = 200


@dataclass(frozen=True)
class PhotoTile:
    id: str
    url: str


# Поле с фото — товара или точки. Числа для скриптов страницы тоже здесь:
# своих копий правил у скриптов нет
@dataclass(frozen=True)
class PhotoField:
    tiles: tuple[PhotoTile, ...]
    min_count: int
    max_count: int
    # До какой стороны сжать фото перед отправкой и сколько точек нужно
    # по короткой стороне после этого
    max_side: int
    min_short_side: int
    # Ошибки, которые может показать скрипт: текст каждой — из messages.html
    errors: tuple[AppError, ...]


# Аватарка: плитка, если она есть, какой квадрат вырезать и из какой картинки
@dataclass(frozen=True)
class AvatarField:
    tile: PhotoTile | None
    side: int
    max_side: int
    min_short_side: int
    errors: tuple[AppError, ...]


async def _photo_tiles(
    session: AsyncSession, seller_id: uuid.UUID, raw_photo_ids: Iterable[str], size: PhotoSize,
) -> tuple[PhotoTile, ...]:
    """После ошибки оставить те же плитки. Проверить весь набор одним запросом."""
    parsed = (parse_uuid(value) for value in islice(raw_photo_ids, MAX_PHOTO_TILES))
    photo_ids = [photo_id for photo_id in parsed if photo_id is not None]
    published = await own_published_photo_ids(session, seller_id, photo_ids)
    return tuple(
        PhotoTile(id=str(photo_id), url=photo_url(photo_id, size, published=photo_id in published))
        for photo_id in photo_ids
    )


# Чем может кончиться загрузка одного фото. min_short_side — сколько точек
# нужно этому полю по короткой стороне
def _upload_errors(min_short_side: int) -> tuple[AppError, ...]:
    return (
        photo_file_too_large(),
        PhotoFileUnreadable(),
        PhotoTooSmall(min_side=min_short_side),
        PhotosTemporarilyUnavailable(),
        PhotoUploadLimitReached(),
        EmailNotConfirmed(),
        LoginRequired(),
        ActiveAccountRequired(),
        CsrfTokenInvalid(),
    )


async def photo_field(
    session: AsyncSession, seller_id: uuid.UUID, raw_photo_ids: Iterable[str], limits: PhotoLimits,
) -> PhotoField:
    return PhotoField(
        tiles=await _photo_tiles(session, seller_id, raw_photo_ids, PhotoSize.MEDIUM),
        min_count=limits.min_count,
        max_count=limits.max_count,
        max_side=PHOTO_MAX_SIDES[PhotoSize.LARGE],
        min_short_side=MIN_SHORT_SIDE,
        errors=(
            *_upload_errors(MIN_SHORT_SIDE),
            PhotosRequired(min_count=limits.min_count),
            TooManyPhotos(max_count=limits.max_count),
        ),
    )


async def avatar_field(session: AsyncSession, seller_id: uuid.UUID, raw_photo_id: str) -> AvatarField:
    tiles = await _photo_tiles(session, seller_id, [raw_photo_id], PhotoSize.SMALL)
    return AvatarField(
        tile=tiles[0] if tiles else None,
        side=AVATAR_SIDE,
        max_side=PHOTO_MAX_SIDES[PhotoSize.LARGE],
        min_short_side=AVATAR_SOURCE_MIN_SIDE,
        errors=_upload_errors(AVATAR_SOURCE_MIN_SIDE),
    )


# Поля одного дня в форме: hours_mon_closed, hours_mon_opens, hours_mon_closes …
def opening_hours_field_name(weekday: str, part: str) -> str:
    return f"hours_{weekday}_{part}"


def trade_point_input_from_form(form: FormValues) -> TradePointInput:
    return TradePointInput(
        avatar_photo_id=form_text(form, "avatar_photo_id"),
        photo_ids=form_texts(form, "photo_ids"),
        name=form_text(form, "name"),
        slug=form_text(form, "slug"),
        # Поле состояния называется одинаково в формах точки и товара
        goods_condition=form_text(form, "condition"),
        category_ids=form_texts(form, "category_ids"),
        kind=form_text(form, "kind"),
        city_id=form_text(form, "city_id"),
        address=form_text(form, "address"),
        location_details=form_text(form, "location_details"),
        opening_hours=tuple(
            DayInput(
                is_closed=form_text(form, opening_hours_field_name(weekday, "closed")) != "",
                opens=form_text(form, opening_hours_field_name(weekday, "opens")),
                closes=form_text(form, opening_hours_field_name(weekday, "closes")),
            )
            for weekday in WEEKDAYS
        ),
        opening_hours_note=form_text(form, "opening_hours_note"),
        payment_methods=form_texts(form, "payment_methods"),
        description=form_text(form, "description"),
        legal_status=form_text(form, "legal_status"),
        inn=form_text(form, "inn"),
    )


def product_input_from_form(form: FormValues) -> ProductInput:
    return ProductInput(
        photo_ids=form_texts(form, "photo_ids"),
        name=form_text(form, "name"),
        condition=form_text(form, "condition"),
        category_id=form_text(form, "category_id"),
        price=form_text(form, "price"),
        price_unit=form_text(form, "price_unit"),
        availability=form_text(form, "availability"),
        brand=form_text(form, "brand"),
        origin=form_text(form, "origin"),
        description=form_text(form, "description"),
        # Галочка: браузер присылает поле, только если она отмечена
        has_marking_code=form_text(form, "has_marking_code") != "",
    )
