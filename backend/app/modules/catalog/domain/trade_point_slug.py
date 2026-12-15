import re

from app.modules.catalog.domain.errors import TradePointSlugInvalid, TradePointSlugTaken
from app.modules.catalog.domain.reserved_slugs import BRAND_NAMES, RESERVED_SLUGS

# Ссылка на точку: donseller.ru/<ссылка>. По ней точку найдут покупатели
# и поисковики. Только латиница, цифры и дефис: ссылка везде выглядит
# одинаково, а «dоnseller» с кириллической «о» не пройдёт. Свободна ли
# ссылка среди точек, проверяет ensure_slug_free (trade_point.py),
# от одновременной записи защищает UNIQUE в базе

SLUG_MIN_LENGTH = 3
SLUG_MAX_LENGTH = 40
# Слова из латинских букв и цифр через одиночный дефис: дефис не в начале,
# не в конце и не два подряд
_SLUG_PATTERN = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")


# Пробелы по краям убираются, буквы становятся строчными: My-Shop и my-shop —
# одна ссылка. Вставленная целиком ссылка (https://donseller.ru/my-shop/)
# сводится к последней части
def normalize_slug(raw_slug: str) -> str:
    return raw_slug.strip().lower().rstrip("/").rpartition("/")[2]


# Ссылка занята сайтом: слово из резерва или название проекта внутри
def is_reserved_slug(slug: str) -> bool:
    return slug in RESERVED_SLUGS or any(brand in slug for brand in BRAND_NAMES)


def is_slug_format_valid(slug: str) -> bool:
    return SLUG_MIN_LENGTH <= len(slug) <= SLUG_MAX_LENGTH and bool(_SLUG_PATTERN.fullmatch(slug))


# Ссылка из формы: формат и резерв. Занятая сайтом ссылка — та же ошибка,
# что занятая другой точкой: действие у продавца одно, выбрать другую
def parse_slug(raw_slug: str) -> str:
    slug = normalize_slug(raw_slug)
    if not is_slug_format_valid(slug):
        raise TradePointSlugInvalid(min_length=SLUG_MIN_LENGTH, max_length=SLUG_MAX_LENGTH)
    if is_reserved_slug(slug):
        raise TradePointSlugTaken()
    return slug
