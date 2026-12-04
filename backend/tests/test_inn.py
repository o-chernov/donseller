import pytest

from app.core.inn import is_valid_inn
from conftest import TEST_INN_10_DIGITS, TEST_INN_12_DIGITS

# Контрольные цифры ИНН по алгоритму ФНС: 10 цифр у организации,
# 12 — у ИП и физлица


# ИНН ПАО Сбербанк публичный: по нему видно, что алгоритм совпадает с ФНС.
# Тестовые ИНН — с кодом региона 00, такие не выдаются
@pytest.mark.parametrize("inn", ["7707083893", TEST_INN_10_DIGITS, TEST_INN_12_DIGITS])
def test_valid_inn(inn: str) -> None:
    assert is_valid_inn(inn)


@pytest.mark.parametrize(
    "inn",
    [
        # Опечатка в одной цифре меняет контрольную
        "7707083894",
        "001234567888",
        "001234567897",
        # Не та длина
        "",
        "770708389",
        "77070838930",
        "0012345678870",
        # Не только цифры 0–9: буквы, пробел, цифры другой письменности
        "77070838a3",
        "7707 83893",
        "٧٧٠٧٠٨٣٨٩٣",
    ],
)
def test_invalid_inn(inn: str) -> None:
    assert not is_valid_inn(inn)
