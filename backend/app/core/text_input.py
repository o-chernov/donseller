import unicodedata

# Очистка текста из форм перед проверкой длины и записью в базу:
# - NFC: «й» из двух символов и «й» из одного становятся одинаковыми;
# - управляющие символы заменяются пробелом: символ NUL PostgreSQL не примет
#   (была бы ошибка 500), остальные невидимы и мешают поиску;
# - убираются символы смены направления письма и пробелы нулевой ширины:
#   ими подменяют вид текста, например переворачивают слово на экране

# Невидимые символы, которые меняют вид текста
_INVISIBLE_CHARACTERS = frozenset(
    "​‎‏‪‫‬‭‮⁦⁧⁨⁩﻿"
)


def _visible_text(value: str, keep_newlines: bool) -> str:
    text = unicodedata.normalize("NFC", value)
    characters = []
    for character in text:
        if character in _INVISIBLE_CHARACTERS:
            continue
        if character == "\n" and keep_newlines:
            characters.append(character)
        elif unicodedata.category(character) == "Cc":
            characters.append(" ")
        else:
            characters.append(character)
    return "".join(characters)


# Однострочное поле (название, адрес): пробелы по краям убраны,
# пробелы и табуляции внутри схлопнуты в один пробел
def clean_single_line(value: str) -> str:
    return " ".join(_visible_text(value, keep_newlines=False).split())


# Многострочное поле (описание): переносы строк остаются, \r\n становится \n,
# пробелы в конце строк и пустые строки по краям убраны
def clean_multiline(value: str) -> str:
    text = value.replace("\r\n", "\n").replace("\r", "\n")
    lines = _visible_text(text, keep_newlines=True).split("\n")
    return "\n".join(line.rstrip() for line in lines).strip()


# Ключ поиска: регистр и «ё» не важны — «Ёжик» и «ежик» дают один ключ.
# Строится в Python, а не функцией lower() базы: для кириллицы её результат
# зависит от локали базы, а локаль общей базы на сервере задаём не мы
def search_key(value: str) -> str:
    return " ".join(value.casefold().replace("ё", "е").split())
