# ИНН: проверка контрольных цифр по алгоритму ФНС. У организации 10 цифр
# и одна контрольная, у ИП и физического лица — 12 цифр и две контрольные.
# Контрольная цифра — сумма цифр с весами по модулю 11, затем по модулю 10.
# Опечатка почти всегда меняет контрольную цифру, поэтому её видно сразу,
# без запроса в ФНС. Существует ли такой ИНН, проверка не говорит

_WEIGHTS_FOR_10_DIGITS = (2, 4, 10, 3, 5, 9, 4, 6, 8)
_WEIGHTS_FOR_11TH_DIGIT = (7, 2, 4, 10, 3, 5, 9, 4, 6, 8)
_WEIGHTS_FOR_12TH_DIGIT = (3, 7, 2, 4, 10, 3, 5, 9, 4, 6, 8)


def _check_digit(digits: str, weights: tuple[int, ...]) -> int:
    return sum(int(digit) * weight for digit, weight in zip(digits, weights)) % 11 % 10


# ИНН — строка только из цифр 0–9. isdigit() пропустил бы и цифры других
# письменностей («٣»), поэтому сначала isascii()
def is_valid_inn(inn: str) -> bool:
    if not (inn.isascii() and inn.isdigit()):
        return False
    if len(inn) == 10:
        return _check_digit(inn, _WEIGHTS_FOR_10_DIGITS) == int(inn[9])
    if len(inn) == 12:
        return (
            _check_digit(inn, _WEIGHTS_FOR_11TH_DIGIT) == int(inn[10])
            and _check_digit(inn, _WEIGHTS_FOR_12TH_DIGIT) == int(inn[11])
        )
    return False
