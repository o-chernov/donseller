import asyncio
import uuid
from datetime import UTC, datetime, time, timedelta
from decimal import Decimal

import pytest

from app.core.errors import AppError, ValidationFailed
from app.core.identifiers import parse_uuid
from app.core.templating import display_price
from app.core.text_input import clean_multiline, clean_single_line, search_key
from app.modules.catalog.domain.errors import (
    AddressRequired,
    ConditionNotAccepted,
    ConditionRequired,
    InnInvalid,
    LegalStatusRequired,
    ModerationItemChanged,
    OpeningHoursEmpty,
    OpeningHoursInvalid,
    PaymentMethodInvalid,
    PriceInvalid,
    ProductDescriptionInvalid,
    RejectionCommentRequired,
    RejectionCommentTooLong,
    RejectionReasonRequired,
    TradePointCategoriesInvalid,
    TradePointDescriptionInvalid,
    TradePointNameInvalid,
    TradePointSlugInvalid,
    TradePointSlugTaken,
)
from app.modules.catalog.domain.item_condition import ItemCondition, parse_condition
from app.modules.catalog.domain.legal_status import LegalStatus, parse_inn
from app.modules.catalog.domain.moderation import (
    ModeratedItemKind,
    ModerationStatus,
    ModerationVerdict,
    RejectionReason,
    parse_rejection,
    should_apply_verdict,
)
from app.modules.catalog.domain.opening_hours import (
    WEEKDAYS,
    DayInput,
    WeeklyHours,
    parse_weekly_hours,
)
from app.modules.catalog.domain.photo_set import PhotoLimits
from app.modules.catalog.domain.product import (
    Availability,
    PriceUnit,
    Product,
    ProductFields,
    ProductInput,
    apply_product_fields,
    parse_price,
    parse_product_input,
    price_for_form,
)
from app.modules.catalog.domain.product_category import ProductCategory
from app.modules.catalog.domain.trade_point import (
    TradePoint,
    TradePointFields,
    TradePointInput,
    apply_trade_point_fields,
    parse_trade_point_input,
    trade_point_moderated_content,
)
from app.modules.cities.domain.city import City, CityStage
from app.modules.photos.domain.photo import Photo
from app.modules.seller_app.domain.trade_point_opening import OpeningBlock, find_opening_block
from app.modules.tariffs.domain.tariff import Tariff, find_seller_tariff
from conftest import TEST_INN_10_DIGITS, TEST_INN_12_DIGITS

# Правила каталога без базы: часы работы, цена, очистка ввода, повторная
# проверка после правки, тариф и условия открытия точки. Правила фото —
# test_catalog_photos.py: здесь у каждой записи одно и то же фото

NOW = datetime(2026, 12, 3, 12, 0, tzinfo=UTC)
WORKDAY = DayInput(opens="08:00", closes="17:00")
DAY_OFF = DayInput(is_closed=True)
# Категории справочника без базы: направления точки
PLUMBING = ProductCategory(id=uuid.uuid4(), name="Сантехника", position=6)
REPAIR = ProductCategory(id=uuid.uuid4(), name="Строительство и ремонт", position=7)
PHOTO = Photo(id=uuid.uuid4(), width=1600, height=1200)
# Города без базы: точка в подключённом Донецке и соседний город
DONETSK = City(id=uuid.uuid4(), name="Донецк", slug="donetsk", stage=CityStage.RECRUITING)
MAKEEVKA = City(id=uuid.uuid4(), name="Макеевка", slug="makeevka", stage=CityStage.SOON)
PHOTO_LIMITS = PhotoLimits(min_count=1, max_count=5)


def _week(**days: DayInput) -> tuple[DayInput, ...]:
    return tuple(days.get(weekday.value, WORKDAY) for weekday in WEEKDAYS)


def _trade_point_input(**overrides: object) -> TradePointInput:
    values: dict[str, object] = {
        "photo_ids": (str(PHOTO.id),),
        "name": "Сантехника у Сергея",
        "slug": "santehnika-u-sergeya",
        "goods_condition": "new",
        "category_ids": (str(PLUMBING.id),),
        "kind": "store",
        "city_id": str(uuid.uuid4()),
        "address": "ул. Артёма, 1",
        "opening_hours": _week(sun=DAY_OFF),
        "payment_methods": ("cash",),
        "description": "Унитазы, ванны и смесители в наличии",
        "legal_status": "individual_entrepreneur",
        "inn": TEST_INN_12_DIGITS,
    }
    values.update(overrides)
    return TradePointInput(**values)  # type: ignore[arg-type]


def _parse_trade_point(raw: TradePointInput) -> TradePointFields:
    return parse_trade_point_input(raw, PHOTO_LIMITS)


def _apply_trade_point(
    trade_point: TradePoint,
    fields: TradePointFields,
    categories: list[ProductCategory],
    now: datetime,
    city: City = DONETSK,
) -> bool:
    return apply_trade_point_fields(trade_point, fields, city, categories, [PHOTO], None, now)


def _codes(failure: pytest.ExceptionInfo[ValidationFailed]) -> set[str]:
    return {error.code for error in failure.value.errors}


# Очистка ввода и ключ поиска


def test_single_line_text_drops_control_and_direction_characters() -> None:
    # NUL PostgreSQL не примет, ‮ переворачивает текст на экране
    assert clean_single_line("  Унитаз\x00 белый ‮текст\t ") == "Унитаз белый текст"


def test_multiline_text_keeps_line_breaks() -> None:
    assert clean_multiline("Размер: 48\r\nЦвет: синий  \r\n\r\n") == "Размер: 48\nЦвет: синий"


def test_text_is_normalized_to_nfc() -> None:
    # «й» из двух символов (и + знак краткости) становится одним
    assert clean_single_line("й") == "й"


def test_search_key_ignores_case_and_yo() -> None:
    assert search_key("Ёжик  ПЛЮШЕВЫЙ") == "ежик плюшевый"
    assert search_key("ежик") in search_key("Ёжик плюшевый")


def test_uuid_from_address_or_form() -> None:
    value = uuid.uuid4()
    assert parse_uuid(str(value)) == value
    assert parse_uuid("abc") is None
    assert parse_uuid("") is None
    assert parse_uuid(None) is None


# Цена


@pytest.mark.parametrize(
    ("raw_price", "expected"),
    [
        ("12 500", Decimal("12500")),
        ("1 200,50", Decimal("1200.50")),
        ("180", Decimal("180")),
        ("0,01", Decimal("0.01")),
        ("99999999.99", Decimal("99999999.99")),
    ],
)
def test_price_is_parsed(raw_price: str, expected: Decimal) -> None:
    assert parse_price(raw_price) == expected


@pytest.mark.parametrize(
    "raw_price", ["", "0", "abc", "1,234", "NaN", "1e9", "-5", "100000000", "12.5.0"]
)
def test_wrong_price_is_rejected(raw_price: str) -> None:
    with pytest.raises(PriceInvalid):
        parse_price(raw_price)


def test_price_is_shown_with_thousands_and_kopecks() -> None:
    assert display_price(Decimal("12500")) == "12 500 ₽"
    assert display_price(Decimal("1200.50")) == "1 200,50 ₽"
    assert price_for_form(Decimal("12500.00")) == "12500"
    assert price_for_form(Decimal("1200.50")) == "1200,50"


# Часы работы


def test_weekly_hours_round_trip_through_json() -> None:
    hours = parse_weekly_hours(
        _week(sat=DayInput(opens="09:00", closes="00:00"), sun=DayInput(opens="00:00", closes="00:00"))
    )

    restored = WeeklyHours.from_json(hours.to_json())

    assert restored == hours
    assert restored.for_weekday(WEEKDAYS[0])[0].opens == time(8, 0)
    # «До 00:00» — до полуночи, 00:00–00:00 — круглосуточно
    assert not restored.days[5][0].is_round_the_clock
    assert restored.days[6][0].is_round_the_clock


def test_day_off_has_no_intervals() -> None:
    hours = parse_weekly_hours(_week(sun=DAY_OFF))

    assert hours.days[6] == ()
    assert hours.has_working_day()
    assert hours.to_json()["sun"] == []


@pytest.mark.parametrize(
    "day",
    [
        DayInput(opens="17:00", closes="08:00"),
        DayInput(opens="08:00", closes="08:00"),
        DayInput(opens="25:00", closes="26:00"),
        DayInput(opens="8.00", closes="17:00"),
        DayInput(opens="", closes=""),
    ],
)
def test_wrong_hours_name_the_day(day: DayInput) -> None:
    with pytest.raises(OpeningHoursInvalid) as failure:
        parse_weekly_hours(_week(tue=day))

    assert failure.value.params == {"day": "tue"}


# Форма точки


def test_address_is_required_except_home_based() -> None:
    with pytest.raises(ValidationFailed) as failure:
        _parse_trade_point(_trade_point_input(address=""))
    assert _codes(failure) == {AddressRequired.code}

    fields = _parse_trade_point(_trade_point_input(kind="home_based", address=""))
    assert fields.address is None


def test_no_working_days_need_a_note() -> None:
    all_closed = tuple(DAY_OFF for _ in WEEKDAYS)

    with pytest.raises(ValidationFailed) as failure:
        _parse_trade_point(_trade_point_input(opening_hours=all_closed))
    assert _codes(failure) == {OpeningHoursEmpty.code}

    fields = _parse_trade_point(
        _trade_point_input(opening_hours=all_closed, opening_hours_note="по договорённости")
    )
    assert not fields.opening_hours.has_working_day()


def test_all_errors_are_reported_at_once() -> None:
    with pytest.raises(ValidationFailed) as failure:
        _parse_trade_point(
            _trade_point_input(name="С", address="", payment_methods=("bitcoin",))
        )

    assert _codes(failure) == {
        TradePointNameInvalid.code,
        AddressRequired.code,
        PaymentMethodInvalid.code,
    }


def test_payment_methods_keep_list_order_without_repeats() -> None:
    fields = _parse_trade_point(
        _trade_point_input(payment_methods=("transfer", "cash", "transfer"))
    )

    assert [method.value for method in fields.payment_methods] == ["cash", "transfer"]


# Повторная проверка после правки


def _approved_trade_point() -> TradePoint:
    trade_point = TradePoint(id=uuid.uuid4(), seller_id=uuid.uuid4())
    _apply_trade_point(
        trade_point, _parse_trade_point(_trade_point_input()), [PLUMBING], NOW
    )
    trade_point.moderation_status = ModerationStatus.APPROVED
    return trade_point


def test_changing_hours_keeps_approval() -> None:
    trade_point = _approved_trade_point()
    later = NOW + timedelta(hours=1)

    sent = _apply_trade_point(
        trade_point,
        _parse_trade_point(_trade_point_input(opening_hours=_week(sat=DAY_OFF, sun=DAY_OFF))),
        [PLUMBING],
        later,
    )

    assert not sent
    assert trade_point.moderation_status == ModerationStatus.APPROVED


def test_changing_text_sends_to_moderation_again() -> None:
    trade_point = _approved_trade_point()
    later = NOW + timedelta(hours=1)

    sent = _apply_trade_point(
        trade_point,
        _parse_trade_point(_trade_point_input(name="Сантехника и плитка")),
        [PLUMBING],
        later,
    )

    assert sent
    assert trade_point.moderation_status == ModerationStatus.PENDING
    assert trade_point.moderation_requested_at == later


def test_saving_rejected_trade_point_resubmits_it() -> None:
    trade_point = _approved_trade_point()
    trade_point.moderation_status = ModerationStatus.REJECTED

    sent = _apply_trade_point(
        trade_point, _parse_trade_point(_trade_point_input()), [PLUMBING], NOW
    )

    assert sent
    assert trade_point.moderation_status == ModerationStatus.PENDING


# Решение проверки: применяется только к той версии, которую видел
# проверяющий, и только пока запись «на проверке»


def test_verdict_applies_to_checked_version_only() -> None:
    trade_point = _approved_trade_point()
    trade_point.moderation_status = ModerationStatus.PENDING

    assert should_apply_verdict(trade_point, ModerationVerdict.APPROVED, NOW)
    with pytest.raises(ModerationItemChanged):
        should_apply_verdict(trade_point, ModerationVerdict.APPROVED, NOW - timedelta(seconds=1))


def test_repeated_verdict_changes_nothing_and_other_verdict_is_refused() -> None:
    trade_point = _approved_trade_point()

    assert not should_apply_verdict(trade_point, ModerationVerdict.APPROVED, NOW)
    with pytest.raises(ModerationItemChanged):
        should_apply_verdict(trade_point, ModerationVerdict.REJECTED, NOW)


def test_rejection_reasons_depend_on_kind() -> None:
    rejection = parse_rejection(ModeratedItemKind.TRADE_POINT, "not_in_profile", "")

    assert rejection.reason == RejectionReason.NOT_IN_PROFILE
    assert rejection.comment is None
    with pytest.raises(ValidationFailed) as failure:
        parse_rejection(ModeratedItemKind.PRODUCT, "not_in_profile", "")
    assert [type(error) for error in failure.value.errors] == [RejectionReasonRequired]


def test_rejection_comment_rules() -> None:
    with pytest.raises(ValidationFailed) as no_comment:
        parse_rejection(ModeratedItemKind.PRODUCT, "other", "   ")
    with pytest.raises(ValidationFailed) as too_long:
        parse_rejection(ModeratedItemKind.PRODUCT, "spam", "я" * 501)

    assert [type(error) for error in no_comment.value.errors] == [RejectionCommentRequired]
    assert [type(error) for error in too_long.value.errors] == [
        RejectionReasonRequired,
        RejectionCommentTooLong,
    ]
    assert parse_rejection(ModeratedItemKind.PRODUCT, "other", " Дубль\x00товара ").comment == (
        "Дубль товара"
    )


def _parse_product(raw: ProductInput) -> ProductFields:
    return parse_product_input(raw, PHOTO_LIMITS)


def _apply_product(product: Product, fields: ProductFields, now: datetime) -> bool:
    return apply_product_fields(product, fields, [PHOTO], now)


def _product_fields(**overrides: object) -> ProductFields:
    values: dict[str, object] = {
        "photo_ids": (PHOTO.id,),
        "name": "Унитаз-компакт",
        "condition": ItemCondition.NEW,
        "category_id": uuid.uuid4(),
        "price": Decimal("12500"),
        "price_unit": PriceUnit.PIECE,
        "availability": Availability.IN_STOCK,
        "brand": "Cersanit",
        "origin": None,
        "description": "Сиденье с микролифтом, выпуск в стену",
        "has_marking_code": False,
    }
    values.update(overrides)
    return ProductFields(**values)  # type: ignore[arg-type]


def test_product_price_change_keeps_approval_and_name_change_does_not() -> None:
    product = Product(id=uuid.uuid4(), trade_point_id=uuid.uuid4(), is_hidden=False)
    _apply_product(product, _product_fields(), NOW)
    product.moderation_status = ModerationStatus.APPROVED

    assert not _apply_product(product, _product_fields(price=Decimal("11900")), NOW)
    assert product.moderation_status == ModerationStatus.APPROVED

    assert _apply_product(product, _product_fields(name="Унитаз ЁЛКА"), NOW)
    assert product.moderation_status == ModerationStatus.PENDING
    assert product.search_key == "унитаз елка"


# Тариф и условия открытия точки


def test_everyone_is_on_free_tariff_with_one_trade_point() -> None:
    seller_tariff = asyncio.run(find_seller_tariff(None, uuid.uuid4()))  # type: ignore[arg-type]

    assert seller_tariff.tariff == Tariff.FREE
    assert seller_tariff.limits.max_trade_points == 1
    assert seller_tariff.limits.max_product_photos == 5
    assert seller_tariff.limits.max_trade_point_photos == 5


@pytest.mark.parametrize(
    ("is_email_verified", "open_count", "expected"),
    [
        (False, 0, OpeningBlock.EMAIL_NOT_CONFIRMED),
        (True, 1, OpeningBlock.LIMIT_REACHED),
        (True, 0, None),
    ],
)
def test_opening_block(is_email_verified: bool, open_count: int, expected: OpeningBlock | None) -> None:
    assert find_opening_block(is_email_verified, open_count, max_trade_points=1) == expected


def test_errors_carry_form_fields() -> None:
    # Ошибка поля показывается под полем: поле задано в классе ошибки
    errors: list[AppError] = [AddressRequired(), OpeningHoursInvalid(day="mon")]
    assert [error.field for error in errors] == ["address", "opening_hours"]


# Новые поля точки: состояние товаров, направления, описание, статус и ИНН


def test_only_new_goods_are_accepted() -> None:
    assert parse_condition("new") == ItemCondition.NEW
    with pytest.raises(ConditionNotAccepted):
        parse_condition("used")
    with pytest.raises(ConditionRequired):
        parse_condition("")
    with pytest.raises(ConditionRequired):
        parse_condition("refurbished")


def test_used_goods_point_is_rejected_with_other_errors() -> None:
    with pytest.raises(ValidationFailed) as failure:
        _parse_trade_point(_trade_point_input(goods_condition="used", name="С"))

    assert _codes(failure) == {ConditionNotAccepted.code, TradePointNameInvalid.code}


@pytest.mark.parametrize(
    "category_ids",
    [
        (),
        ("not-a-uuid",),
        tuple(str(uuid.uuid4()) for _ in range(4)),
    ],
)
def test_one_to_three_categories_are_needed(category_ids: tuple[str, ...]) -> None:
    with pytest.raises(ValidationFailed) as failure:
        _parse_trade_point(_trade_point_input(category_ids=category_ids))

    assert _codes(failure) == {TradePointCategoriesInvalid.code}
    assert failure.value.errors[0].params == {"min_count": 1, "max_count": 3}


def test_repeated_category_counts_once() -> None:
    fields = _parse_trade_point(
        _trade_point_input(category_ids=(str(PLUMBING.id), str(REPAIR.id), str(PLUMBING.id)))
    )

    assert fields.category_ids == (PLUMBING.id, REPAIR.id)


@pytest.mark.parametrize("description", ["", "   ", "Сантехника", "я" * 1001])
def test_trade_point_description_is_required_from_20_characters(description: str) -> None:
    with pytest.raises(ValidationFailed) as failure:
        _parse_trade_point(_trade_point_input(description=description))

    assert _codes(failure) == {TradePointDescriptionInvalid.code}
    assert failure.value.errors[0].params == {"min_length": 20, "max_length": 1000}


def test_legal_status_and_inn_are_required() -> None:
    with pytest.raises(ValidationFailed) as failure:
        _parse_trade_point(_trade_point_input(legal_status="", inn=""))

    assert _codes(failure) == {LegalStatusRequired.code, InnInvalid.code}


def test_inn_length_depends_on_legal_status() -> None:
    assert parse_inn(TEST_INN_10_DIGITS, LegalStatus.ORGANIZATION) == TEST_INN_10_DIGITS
    # Пробелы, в том числе неразрывные, убираются
    assert parse_inn(" 0012 3456 7887 ", LegalStatus.SELF_EMPLOYED) == TEST_INN_12_DIGITS

    with pytest.raises(InnInvalid) as organization_with_12_digits:
        parse_inn(TEST_INN_12_DIGITS, LegalStatus.ORGANIZATION)
    with pytest.raises(InnInvalid) as entrepreneur_with_10_digits:
        parse_inn(TEST_INN_10_DIGITS, LegalStatus.INDIVIDUAL_ENTREPRENEUR)
    with pytest.raises(InnInvalid) as without_status:
        parse_inn("123", None)

    assert organization_with_12_digits.value.params == {"length": 10}
    assert entrepreneur_with_10_digits.value.params == {"length": 12}
    assert without_status.value.params == {"length": None}


def test_slug_errors_are_reported_with_other_errors() -> None:
    with pytest.raises(ValidationFailed) as invalid:
        _parse_trade_point(_trade_point_input(slug="мой-магазин", name="С"))
    with pytest.raises(ValidationFailed) as reserved:
        _parse_trade_point(_trade_point_input(slug="donetsk"))

    assert _codes(invalid) == {TradePointSlugInvalid.code, TradePointNameInvalid.code}
    assert _codes(reserved) == {TradePointSlugTaken.code}


def test_moderated_content_has_slug_categories_and_seller() -> None:
    trade_point = _approved_trade_point()

    content = trade_point_moderated_content(trade_point)

    assert content["slug"] == "santehnika-u-sergeya"
    assert content["categories"] == "Сантехника"
    assert content["city"] == "Донецк"
    assert content["legal_status"] == "individual_entrepreneur"
    assert content["inn"] == TEST_INN_12_DIGITS


@pytest.mark.parametrize(
    ("overrides", "categories"),
    [
        ({"slug": "santehnika-donetsk"}, [PLUMBING]),
        ({"category_ids": (str(PLUMBING.id), str(REPAIR.id))}, [PLUMBING, REPAIR]),
        ({"legal_status": "organization", "inn": TEST_INN_10_DIGITS}, [PLUMBING]),
    ],
    ids=["slug", "categories", "inn"],
)
def test_slug_categories_and_inn_change_sends_to_moderation_again(
    overrides: dict[str, object], categories: list[ProductCategory]
) -> None:
    trade_point = _approved_trade_point()
    later = NOW + timedelta(hours=1)

    sent = _apply_trade_point(
        trade_point, _parse_trade_point(_trade_point_input(**overrides)), categories, later
    )

    assert sent
    assert trade_point.moderation_status == ModerationStatus.PENDING


# Новые поля товара: состояние, описание, отметка маркировки


def test_product_needs_new_condition_and_description() -> None:
    with pytest.raises(ValidationFailed) as failure:
        _parse_product(
            ProductInput(
                photo_ids=(str(PHOTO.id),),
                name="Унитаз-компакт",
                condition="used",
                category_id=str(uuid.uuid4()),
                price="12500",
                description="Новый",
            )
        )

    assert _codes(failure) == {ConditionNotAccepted.code, ProductDescriptionInvalid.code}
    assert {error.code: error.params for error in failure.value.errors}[
        ProductDescriptionInvalid.code
    ] == {"min_length": 20, "max_length": 3000}


def test_product_marking_change_keeps_approval() -> None:
    product = Product(id=uuid.uuid4(), trade_point_id=uuid.uuid4(), is_hidden=False)
    _apply_product(product, _product_fields(), NOW)
    product.moderation_status = ModerationStatus.APPROVED

    assert not _apply_product(product, _product_fields(has_marking_code=True), NOW)
    assert product.has_marking_code
    assert product.moderation_status == ModerationStatus.APPROVED


# Город — среди проверяемого: от него зависят места в акциях, а адрес сверяют
# с городом
def test_city_change_sends_to_moderation_again() -> None:
    trade_point = _approved_trade_point()
    later = NOW + timedelta(hours=1)

    sent = _apply_trade_point(
        trade_point,
        _parse_trade_point(_trade_point_input(city_id=str(MAKEEVKA.id))),
        [PLUMBING],
        later,
        city=MAKEEVKA,
    )

    assert sent
    assert trade_point.moderation_status == ModerationStatus.PENDING
    assert trade_point.city_id == MAKEEVKA.id
