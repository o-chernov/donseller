from typing import Any, Protocol

from app.modules.catalog.domain.item_condition import ACCEPTED_CONDITIONS, ItemCondition
from app.modules.catalog.domain.legal_status import LegalStatus
from app.modules.catalog.domain.opening_hours import WEEKDAYS, DayInput
from app.modules.catalog.domain.product import Availability, PriceUnit, ProductInput
from app.modules.catalog.domain.trade_point import (
    KINDS_WITH_OPTIONAL_ADDRESS,
    MAX_CATEGORIES,
    MIN_CATEGORIES,
    PaymentMethod,
    TradePointInput,
    TradePointKind,
)

# Поля HTML-форм раздела «Моя точка» → простые данные для сервисов.
# Имена полей — деталь страниц, поэтому перевод здесь, а не в домене.
# Starlette не импортируем: подходит всё, у чего есть get и getlist (FormData)


class FormValues(Protocol):
    def get(self, key: str, default: Any = None) -> Any: ...

    def getlist(self, key: str) -> list[Any]: ...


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


# Значение поля строкой. Файл вместо текста (подделанная форма) — пустое поле
def form_text(form: FormValues, name: str) -> str:
    value = form.get(name)
    return value if isinstance(value, str) else ""


# Все значения поля с несколькими галочками, только строки
def form_texts(form: FormValues, name: str) -> tuple[str, ...]:
    return tuple(value for value in form.getlist(name) if isinstance(value, str))


# Поля одного дня в форме: hours_mon_closed, hours_mon_opens, hours_mon_closes …
def opening_hours_field_name(weekday: str, part: str) -> str:
    return f"hours_{weekday}_{part}"


def trade_point_input_from_form(form: FormValues) -> TradePointInput:
    return TradePointInput(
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
