from app.core.show_more import MAX_SHOWN, normalize_shown

# Список «Показать ещё N»: сколько строк показать по числу из адреса.
# Им пользуются «Пользователи», «Проверка» и «Моя точка», все порциями по 50


def test_shown_count_is_normalized() -> None:
    assert normalize_shown(None, 50) == 50
    assert normalize_shown("abc", 50) == 50
    assert normalize_shown("0", 50) == 50
    assert normalize_shown("70", 50) == 100
    assert normalize_shown("150", 50) == 150
    assert normalize_shown("9" * 30, 50) == MAX_SHOWN
