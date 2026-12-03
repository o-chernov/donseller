import math

# Список «Показать ещё N»: страница показывает первые shown строк, кнопка
# «Показать ещё» добавляет порцию. Число приходит из адреса (?shown=…),
# поэтому его выравниваем. Размер порции — константа каждого списка

# Больше миллиона строк за раз не показываем: такое число в адресе —
# опечатка или подбор, а базе слишком большой LIMIT не по силам
MAX_SHOWN = 1_000_000


# Сколько строк показать: кратно порции, не меньше одной порции
# и не больше MAX_SHOWN. Не число — одна порция
def normalize_shown(raw_shown: str | None, portion_size: int) -> int:
    try:
        requested = int(raw_shown) if raw_shown else portion_size
    except ValueError:
        return portion_size
    requested = min(max(requested, portion_size), MAX_SHOWN)
    return math.ceil(requested / portion_size) * portion_size
