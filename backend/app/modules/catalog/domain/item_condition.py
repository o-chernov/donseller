from enum import StrEnum

from app.modules.catalog.domain.errors import ConditionNotAccepted, ConditionRequired

# Состояние товара: новый или б/у. Одно перечисление на точку (какие товары
# она продаёт) и товар. Donseller сейчас принимает только новые товары.
# Это правило — одно множество ниже: интерфейс показывает и «Б/у», чтобы
# объяснить продавцу, почему так нельзя, а решает сервер


class ItemCondition(StrEnum):
    NEW = "new"
    USED = "used"


# Какие состояния принимаются. Разрешить б/у — добавить сюда USED
ACCEPTED_CONDITIONS = frozenset({ItemCondition.NEW})


# Состояние из формы. Не выбрано или не из списка — ConditionRequired,
# не принимается — ConditionNotAccepted: у продавца разные действия
def parse_condition(raw_condition: str) -> ItemCondition:
    try:
        condition = ItemCondition(raw_condition)
    except ValueError:
        raise ConditionRequired() from None
    if condition not in ACCEPTED_CONDITIONS:
        raise ConditionNotAccepted()
    return condition
