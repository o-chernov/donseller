"""Проверки границ витрины, которым не нужны зарегистрированные маршруты и миграции."""

from dataclasses import fields, is_dataclass
from datetime import UTC, datetime
from typing import TypeAliasType, get_args, get_origin, get_type_hints
from uuid import uuid4

from app.core.database import Base
from app.modules.catalog.domain.phone_reveal_action import UsedPhoneRevealAction
from app.modules.catalog.domain.phone_reveal_count import PhoneRevealCount
from app.modules.management_app.features.review_customer_phone.service import (
    PhoneToReview,
)
from app.modules.seller_app.domain.phone_reveal_summary import (
    MonthlyTotal,
    PhoneRevealSummaryStrategy,
)
from app.modules.seller_app.features.edit_customer_phone.service import (
    CustomerPhoneForm,
)
from app.modules.seller_app.features.my_trade_point.storefront import StorefrontPanel
from app.modules.site.features.preview_storefront.service import (
    HiddenProduct,
    StorefrontPreview,
)
from app.modules.site.features.reveal_phone.service import RevealedPhone
from app.modules.site.features.view_product.service import ProductPage
from app.modules.site.features.view_storefront.layout import (
    STOREFRONT_LAYOUT,
    StorefrontLayout,
)
from app.modules.site.features.view_storefront.ordering import (
    STOREFRONT_ORDERINGS,
    StorefrontOrder,
    StorefrontOrderingStrategy,
)
from app.modules.site.features.view_storefront.service import StorefrontData


# Проверяем также вложенные типы, в том числе варианты цели афиши.
def _public_models() -> set[type]:
    models: set[type] = set()

    def visit(annotation: object) -> None:
        if isinstance(annotation, TypeAliasType):
            visit(annotation.__value__)
        elif get_origin(annotation) is not None:
            assert get_origin(annotation) not in (dict, list, set), annotation
            for argument in get_args(annotation):
                visit(argument)
        elif isinstance(annotation, type):
            assert not issubclass(annotation, Base), annotation
            if is_dataclass(annotation) and annotation not in models:
                models.add(annotation)
                for nested in get_type_hints(annotation).values():
                    visit(nested)

    visit(StorefrontData)
    visit(ProductPage)
    return models


def test_public_models_are_frozen_and_omit_private_fields() -> None:
    models = _public_models()
    assert {StorefrontData, ProductPage} <= models
    for model in models:
        assert model.__dataclass_params__.frozen, model
        names = {field.name for field in fields(model)}
        # Версия для привязки кнопки допустима. Номер возвращает только POST.
        assert {name for name in names if "phone" in name} <= {"phone_revision"}, model
        private_fields = {
            "email",
            "seller_id",
            "seller_email",
            "moderation_status",
            "moderation_requested_at",
            "rejection",
            "rejection_reason",
            "admin_id",
            "benefits",
            "pro_months",
        }
        assert names.isdisjoint(private_fields), model


def test_preview_is_an_outer_shell_around_the_same_layout_data() -> None:
    assert get_type_hints(StorefrontPreview)["data"] is StorefrontData
    assert get_type_hints(StorefrontLayout.compose)["data"] is StorefrontData
    assert _public_models().isdisjoint({StorefrontPanel, StorefrontPreview, HiddenProduct})


def test_phone_is_not_part_of_debug_representation() -> None:
    marker = "private-contact"
    objects = (
        CustomerPhoneForm(uuid4(), marker, None, None, uuid4()),
        PhoneToReview(uuid4(), "Shop", marker, uuid4(), datetime.now(UTC)),
        RevealedPhone(marker),
    )
    for value in objects:
        assert marker not in repr(value)


def test_statistics_have_only_monthly_counts_and_short_lived_keys() -> None:
    counts = PhoneRevealCount.__table__
    assert set(counts.primary_key.columns.keys()) == {"trade_point_id", "month", "source"}
    assert set(counts.columns.keys()) == {"trade_point_id", "month", "source", "count"}
    assert counts.c.month.type.timezone
    actions = UsedPhoneRevealAction.__table__
    assert set(actions.primary_key.columns.keys()) == {"id"}
    assert set(actions.columns.keys()) == {"id", "expires_at"}
    assert actions.c.expires_at.type.timezone


def test_each_extension_has_one_responsibility() -> None:
    assert StorefrontLayout.__abstractmethods__ == {"compose"}
    assert StorefrontOrderingStrategy.__abstractmethods__ == {"order_terms"}
    assert PhoneRevealSummaryStrategy.__abstractmethods__ == {"summarize"}
    assert isinstance(STOREFRONT_LAYOUT, StorefrontLayout)
    assert isinstance(MonthlyTotal(), PhoneRevealSummaryStrategy)
    assert set(STOREFRONT_ORDERINGS) == set(StorefrontOrder)
    assert all(
        isinstance(strategy, StorefrontOrderingStrategy) for strategy in STOREFRONT_ORDERINGS.values()
    )
