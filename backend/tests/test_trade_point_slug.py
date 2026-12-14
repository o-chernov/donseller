import re

import pytest
from fastapi.routing import iter_route_contexts

from app.main import app
from app.modules.catalog.domain.errors import TradePointSlugInvalid, TradePointSlugTaken
from app.modules.catalog.domain.reserved_slugs import (
    BRAND_NAMES,
    DNR_CITIES,
    RESERVED_SLUGS,
)
from app.modules.catalog.domain.trade_point_slug import (
    SLUG_MAX_LENGTH,
    is_reserved_slug,
    normalize_slug,
    parse_slug,
)
from conftest import query

# Ссылка на точку donseller.ru/<ссылка>: формат, резерв имён сайта
# и проверка резерва по маршрутам приложения

# Формат ссылки — как в trade_point_slug.py: слова через одиночный дефис
_SLUG_FORMAT = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")


@pytest.mark.parametrize(
    ("raw_slug", "expected"),
    [
        ("  My-Shop ", "my-shop"),
        ("https://donseller.ru/mebel-na-mira/", "mebel-na-mira"),
        ("donseller.ru/obuv-24", "obuv-24"),
    ],
)
def test_slug_is_normalized(raw_slug: str, expected: str) -> None:
    assert normalize_slug(raw_slug) == expected
    assert parse_slug(raw_slug) == expected


@pytest.mark.parametrize(
    "raw_slug",
    [
        "ab",
        "a" * (SLUG_MAX_LENGTH + 1),
        "-mebel",
        "mebel-",
        "mebel--donetsk",
        "mebel_donetsk",
        "mebel donetsk",
        "мебель",
        # Кириллическая «о» вместо латинской: так не выдать себя за другого
        "mebel-dоnetsk",
        "",
    ],
)
def test_wrong_slug_format_is_rejected(raw_slug: str) -> None:
    with pytest.raises(TradePointSlugInvalid) as failure:
        parse_slug(raw_slug)

    assert failure.value.params == {"min_length": 3, "max_length": 40}


@pytest.mark.parametrize(
    "raw_slug",
    [
        # Раздел сайта сейчас и в будущем, по-английски и по-русски
        "account",
        "catalog",
        "katalog",
        # Города и регионы
        "donetsk",
        "moskva",
        "spb",
        "dnr",
        # Название проекта — и внутри ссылки
        "donseller",
        "my-donseller-shop",
        "agorika-mebel",
    ],
)
def test_reserved_slug_is_taken(raw_slug: str) -> None:
    with pytest.raises(TradePointSlugTaken):
        parse_slug(raw_slug)


def test_ordinary_slug_with_city_inside_is_free() -> None:
    assert parse_slug("mebel-donetsk") == "mebel-donetsk"
    assert not is_reserved_slug("santehnika-u-sergeya")


# Резерв сам должен проходить формат ссылки — иначе слово в нём ничего
# не защищает (его и так нельзя ввести)
def test_reserved_words_match_slug_format() -> None:
    wrong = sorted(word for word in RESERVED_SLUGS if not _SLUG_FORMAT.fullmatch(word))

    assert wrong == []
    assert all(_SLUG_FORMAT.fullmatch(brand) for brand in BRAND_NAMES)
    assert len(DNR_CITIES) == 24


# Пути всех маршрутов приложения, в порядке проверки. FastAPI хранит
# подключённые роутеры обёртками, поэтому обходим их функцией FastAPI, а не
# списком app.routes: в нём видны только маршруты самого приложения
def _route_paths() -> list[str]:
    return [context.path for context in iter_route_contexts(app.routes)]


# Каждый раздел сайта на корне (первая часть адреса), который по формату мог бы
# быть ссылкой на точку, зарезервирован. Новый раздел без резерва уронит тест:
# иначе точка могла бы занять адрес раньше раздела
def test_every_site_section_is_reserved() -> None:
    first_parts = set()
    for path in _route_paths():
        first_part = path.strip("/").split("/")[0]
        if first_part and _SLUG_FORMAT.fullmatch(first_part):
            first_parts.add(first_part)

    # Проверка самой проверки: разделы из подключённых роутеров видны
    assert {"login", "account", "register"} <= first_parts
    assert sorted(first_parts - RESERVED_SLUGS) == []


# Лендинг города ловит любое слово на корне, поэтому стоит последним:
# разделы сайта и /health должны сработать раньше
def test_city_landing_is_the_last_route() -> None:
    assert _route_paths()[-1] == "/{slug}"


# Адреса лендингов городов из справочника заняты и для ссылок на точки:
# иначе магазин мог бы назваться «gorlovka» раньше, чем город откроется
def test_city_addresses_are_reserved() -> None:
    city_slugs = {row["slug"] for row in query("SELECT slug FROM cities")}

    assert len(city_slugs) == 24
    assert sorted(city_slugs - RESERVED_SLUGS) == []
