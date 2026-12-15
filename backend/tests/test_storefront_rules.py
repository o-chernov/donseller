"""Границы локального календаря, ограничения выдачи и срок действий."""

import uuid
from dataclasses import replace
from datetime import UTC, datetime, time, timedelta

import pytest

from app.core.errors import ValidationFailed
from app.modules.auth.domain.email_confirmation import (
    create_email_confirmation_token,
    read_email_confirmation_token,
)
from app.modules.auth.domain.errors import ConfirmationLinkInvalid
from app.modules.catalog.domain.errors import (
    CustomerPhoneUnavailable,
    TradePointNotFound,
)
from app.modules.catalog.domain.opening_hours import TimeInterval, Weekday, WeeklyHours
from app.modules.catalog.domain.phone_reveal_count import reveal_month
from app.modules.catalog.domain.storefront import hours_today, public_slug
from app.modules.catalog.domain.storefront_banner import BannerInput, parse_banner_input
from app.modules.site.features.reveal_phone.pages import (
    PHONE_ACTION_LIFETIME,
    issue_phone_action,
    verify_phone_action,
)
from app.modules.site.features.view_storefront.ordering import StorefrontOrder
from app.modules.site.features.view_storefront.service import (
    MAX_SHOWN,
    parse_storefront_filters,
)

MONDAY = datetime(2026, 12, 14, 6, tzinfo=UTC)


def test_opening_hours_follow_local_intervals() -> None:
    office = TimeInterval(time(9), time(18))
    late = TimeInterval(time(19), time.min)
    always = TimeInterval(time.min, time.min)
    schedule = WeeklyHours(((office, late), (always,), (), (), (), (), ()))
    assert hours_today(WeeklyHours(((),) * 7), MONDAY) is None
    assert hours_today(schedule, MONDAY - timedelta(minutes=1)).current_interval is None
    assert hours_today(schedule, MONDAY).current_interval == office
    assert hours_today(schedule, MONDAY + timedelta(hours=9)).current_interval is None
    assert hours_today(schedule, MONDAY + timedelta(hours=14)).current_interval == late
    tomorrow = hours_today(schedule, MONDAY + timedelta(hours=15))
    assert tomorrow.weekday == Weekday.TUE and tomorrow.current_interval == always
    assert hours_today(schedule, MONDAY + timedelta(days=2)).current_interval is None


def test_last_day_of_banner_and_month_use_same_utc_boundary() -> None:
    raw = BannerInput(
        "Афиша", str(uuid.uuid4()), "2026-12-31", "2026-12-31", product_id=str(uuid.uuid4())
    )
    fields = parse_banner_input(raw)
    assert fields.starts_at == datetime(2026, 12, 30, 21, tzinfo=UTC)
    assert fields.ends_at == datetime(2026, 12, 31, 21, tzinfo=UTC)
    assert reveal_month(fields.ends_at) == fields.ends_at
    assert reveal_month(fields.ends_at - timedelta(seconds=1)) == datetime(2026, 11, 30, 21, tzinfo=UTC)
    for invalid in (
        replace(raw, last_day="2026-12-30"),
        replace(raw, last_day="9999-12-31"),
        replace(raw, product_id=""),
        replace(raw, category_id=str(uuid.uuid4())),
        replace(raw, product_id="https://example.com/"),
        replace(raw, title=" "),
    ):
        with pytest.raises(ValidationFailed):
            parse_banner_input(invalid)


def test_phone_form_is_signed_and_expires() -> None:
    point, version, product = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    token = issue_phone_action(point, version, product, MONDAY)
    action = verify_phone_action(token, MONDAY)
    assert (action.trade_point_id, action.phone_revision, action.product_id) == (point, version, product)
    with pytest.raises(CustomerPhoneUnavailable):
        verify_phone_action("x" + token, MONDAY)
    with pytest.raises(CustomerPhoneUnavailable):
        verify_phone_action(token, MONDAY + PHONE_ACTION_LIFETIME)


def test_public_filters_limit_query_and_skip_untrusted_values() -> None:
    filters = parse_storefront_filters(
        search="a" * 200, category="?", in_stock="?", order="?", offset="-1", shown="999999999"
    )
    assert filters.shown == MAX_SHOWN and filters.offset == 0
    assert filters.order == StorefrontOrder.NEWEST
    assert not filters.in_stock_only and filters.category_id is None and len(filters.search) == 100
    assert public_slug("My-Point") == "my-point"
    for slug in ("account", "мебель", "foo\x00", "https://example.com/my-point", " shop ", "Kitchen"):
        with pytest.raises(TradePointNotFound):
            public_slug(slug)


def test_phone_and_confirmation_tokens_are_not_interchangeable() -> None:
    now = datetime.now(UTC)
    email = create_email_confirmation_token(uuid.uuid4(), "owner@example.com", now)
    action = issue_phone_action(uuid.uuid4(), uuid.uuid4(), None, now)
    with pytest.raises(CustomerPhoneUnavailable):
        verify_phone_action(email, now)
    with pytest.raises(ConfirmationLinkInvalid):
        read_email_confirmation_token(action)
