import re
from dataclasses import dataclass
from datetime import date

from app.core.errors import AppError, ValidationFailed
from app.core.text_input import clean_single_line
from app.modules.cities.domain.city import COMMUNITY_URL_MAX_LENGTH, City
from app.modules.cities.domain.errors import MaxUrlInvalid, OpeningDateInvalid, VkUrlInvalid

# Дата открытия и ссылки на сообщества города — форма на странице города
# в админке. Дату видят на лендинге, ссылки — кнопки «Группа ВКонтакте»
# и «Канал в MAX»

# Дата из поля type="date" приходит как 2027-02-01. Границы — от опечатки
# в годе, а не правило бизнеса
OPENING_DATE_MIN_YEAR = 2000
OPENING_DATE_MAX_YEAR = 2100

# Ссылка сверяется целиком: с выбором «хоста» из разобранного адреса
# https://evil.com\@vk.com/x прошла бы как vk.com, а браузер открыл бы
# evil.com. Путь — только латиница, цифры и _ . - /
_VK_URL_PATTERN = re.compile(r"https://(?:m\.)?vk\.(?:com|ru)/[A-Za-z0-9_./-]+")
_MAX_URL_PATTERN = re.compile(r"https://(?:web\.)?max\.ru/[A-Za-z0-9_./-]+")


@dataclass(frozen=True)
class CityDetailsInput:
    opening_date: str = ""
    vk_url: str = ""
    max_url: str = ""


@dataclass(frozen=True)
class CityDetails:
    opening_date: date | None
    vk_url: str | None
    max_url: str | None


def _opening_date(raw_date: str, errors: list[AppError]) -> date | None:
    text = raw_date.strip()
    if not text:
        return None
    try:
        value = date.fromisoformat(text)
    except ValueError:
        errors.append(OpeningDateInvalid())
        return None
    if not OPENING_DATE_MIN_YEAR <= value.year <= OPENING_DATE_MAX_YEAR:
        errors.append(OpeningDateInvalid())
        return None
    return value


# Ссылку часто копируют без схемы («vk.com/donseller_gorlovka») или с http:
# приводим к https и сверяем с выражением
def _community_url(
    raw_url: str, pattern: re.Pattern[str], error: AppError, errors: list[AppError]
) -> str | None:
    text = clean_single_line(raw_url)
    if not text:
        return None
    if text.startswith("http://"):
        text = "https://" + text.removeprefix("http://")
    elif not text.startswith("https://"):
        text = "https://" + text
    if len(text) > COMMUNITY_URL_MAX_LENGTH or not pattern.fullmatch(text):
        errors.append(error)
        return None
    return text


# Все ошибки сразу, чтобы админ исправил их за один раз
def parse_city_details(raw: CityDetailsInput) -> CityDetails:
    errors: list[AppError] = []
    opening_date = _opening_date(raw.opening_date, errors)
    vk_url = _community_url(raw.vk_url, _VK_URL_PATTERN, VkUrlInvalid(), errors)
    max_url = _community_url(raw.max_url, _MAX_URL_PATTERN, MaxUrlInvalid(), errors)
    if errors:
        raise ValidationFailed(errors)
    return CityDetails(opening_date=opening_date, vk_url=vk_url, max_url=max_url)


def apply_city_details(city: City, details: CityDetails) -> None:
    city.opening_date = details.opening_date
    city.vk_url = details.vk_url
    city.max_url = details.max_url


# Форма, заполненная из города
def city_details_input_from(city: City) -> CityDetailsInput:
    return CityDetailsInput(
        opening_date=city.opening_date.isoformat() if city.opening_date else "",
        vk_url=city.vk_url or "",
        max_url=city.max_url or "",
    )
