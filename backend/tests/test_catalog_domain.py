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
    ModerationItemChanged,
    OpeningHoursEmpty,
    OpeningHoursInvalid,
    PaymentMethodInvalid,
    PriceInvalid,
    RejectionCommentRequired,
    RejectionCommentTooLong,
    RejectionReasonRequired,
    TradePointNameInvalid,
)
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
from app.modules.catalog.domain.product import (
    Availability,
    PriceUnit,
    Product,
    ProductFields,
    apply_product_fields,
    parse_price,
    price_for_form,
)
from app.modules.catalog.domain.trade_point import (
    TradePoint,
    TradePointInput,
    apply_trade_point_fields,
    parse_trade_point_input,
)
from app.modules.seller_app.domain.trade_point_opening import OpeningBlock, find_opening_block
from app.modules.tariffs.domain.tariff import Tariff, find_seller_tariff

# Правила каталога без базы: часы работы, цена, очистка ввода, повторная
# проверка после правки, тариф и условия открытия точки

NOW = datetime(2026, 12, 3, 12, 0, tzinfo=UTC)
WORKDAY = DayInput(opens="08:00", closes="17:00")
DAY_OFF = DayInput(is_closed=True)


def _week(**days: DayInput) -> tuple[DayInput, ...]:
    return tuple(days.get(weekday.value, WORKDAY) for weekday in WEEKDAYS)


def _trade_point_input(**overrides: object) -> TradePointInput:
    values: dict[str, object] = {
        "name": "Сантехника у Сергея",
        "kind": "store",
        "city_id": str(uuid.uuid4()),
        "address": "ул. Артёма, 1",
        "opening_hours": _week(sun=DAY_OFF),
        "payment_methods": ("cash",),
    }
    values.update(overrides)
    return TradePointInput(**values)  # type: ignore[arg-type]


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
        parse_trade_point_input(_trade_point_input(address=""))
    assert _codes(failure) == {AddressRequired.code}

    fields = parse_trade_point_input(_trade_point_input(kind="home_based", address=""))
    assert fields.address is None


def test_no_working_days_need_a_note() -> None:
    all_closed = tuple(DAY_OFF for _ in WEEKDAYS)

    with pytest.raises(ValidationFailed) as failure:
        parse_trade_point_input(_trade_point_input(opening_hours=all_closed))
    assert _codes(failure) == {OpeningHoursEmpty.code}

    fields = parse_trade_point_input(
        _trade_point_input(opening_hours=all_closed, opening_hours_note="по договорённости")
    )
    assert not fields.opening_hours.has_working_day()


def test_all_errors_are_reported_at_once() -> None:
    with pytest.raises(ValidationFailed) as failure:
        parse_trade_point_input(
            _trade_point_input(name="С", address="", payment_methods=("bitcoin",))
        )

    assert _codes(failure) == {
        TradePointNameInvalid.code,
        AddressRequired.code,
        PaymentMethodInvalid.code,
    }


def test_payment_methods_keep_list_order_without_repeats() -> None:
    fields = parse_trade_point_input(
        _trade_point_input(payment_methods=("transfer", "cash", "transfer"))
    )

    assert [method.value for method in fields.payment_methods] == ["cash", "transfer"]


# Повторная проверка после правки


def _approved_trade_point() -> TradePoint:
    trade_point = TradePoint(id=uuid.uuid4(), seller_id=uuid.uuid4())
    apply_trade_point_fields(trade_point, parse_trade_point_input(_trade_point_input()), NOW)
    trade_point.moderation_status = ModerationStatus.APPROVED
    return trade_point


def test_changing_hours_keeps_approval() -> None:
    trade_point = _approved_trade_point()
    later = NOW + timedelta(hours=1)

    sent = apply_trade_point_fields(
        trade_point,
        parse_trade_point_input(_trade_point_input(opening_hours=_week(sat=DAY_OFF, sun=DAY_OFF))),
        later,
    )

    assert not sent
    assert trade_point.moderation_status == ModerationStatus.APPROVED


def test_changing_text_sends_to_moderation_again() -> None:
    trade_point = _approved_trade_point()
    later = NOW + timedelta(hours=1)

    sent = apply_trade_point_fields(
        trade_point, parse_trade_point_input(_trade_point_input(name="Сантехника и плитка")), later
    )

    assert sent
    assert trade_point.moderation_status == ModerationStatus.PENDING
    assert trade_point.moderation_requested_at == later


def test_saving_rejected_trade_point_resubmits_it() -> None:
    trade_point = _approved_trade_point()
    trade_point.moderation_status = ModerationStatus.REJECTED

    sent = apply_trade_point_fields(
        trade_point, parse_trade_point_input(_trade_point_input()), NOW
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


def _product_fields(**overrides: object) -> ProductFields:
    values: dict[str, object] = {
        "name": "Унитаз-компакт",
        "category_id": uuid.uuid4(),
        "price": Decimal("12500"),
        "price_unit": PriceUnit.PIECE,
        "availability": Availability.IN_STOCK,
        "brand": "Cersanit",
        "origin": None,
        "description": None,
    }
    values.update(overrides)
    return ProductFields(**values)  # type: ignore[arg-type]


def test_product_price_change_keeps_approval_and_name_change_does_not() -> None:
    product = Product(id=uuid.uuid4(), trade_point_id=uuid.uuid4(), is_hidden=False)
    apply_product_fields(product, _product_fields(), NOW)
    product.moderation_status = ModerationStatus.APPROVED

    assert not apply_product_fields(product, _product_fields(price=Decimal("11900")), NOW)
    assert product.moderation_status == ModerationStatus.APPROVED

    assert apply_product_fields(product, _product_fields(name="Унитаз ЁЛКА"), NOW)
    assert product.moderation_status == ModerationStatus.PENDING
    assert product.search_key == "унитаз елка"


# Тариф и условия открытия точки


def test_everyone_is_on_free_tariff_with_one_trade_point() -> None:
    seller_tariff = asyncio.run(find_seller_tariff(None, uuid.uuid4()))  # type: ignore[arg-type]

    assert seller_tariff.tariff == Tariff.FREE
    assert seller_tariff.limits.max_trade_points == 1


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
