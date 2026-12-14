import re
import uuid
from dataclasses import dataclass
from datetime import date
from enum import StrEnum

from sqlalchemy import ColumnElement, ForeignKey, String, UniqueConstraint, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column
from uuid6 import uuid7

from app.core.database import Base
from app.core.errors import ValidationFailed
from app.modules.cities.domain.errors import CityNotFound, CityStageInvalid

# Города, где могут быть точки, и этап Donseller в каждом. Справочник
# заполняет миграция (города ДНР); города других регионов — новые строки,
# код не меняется. На остальной сайт город влияет одним правилом — подключён
# ли он (is_city_connected, connected_city_condition): форма точки, проверка,
# порог, места в акциях и лендинг спрашивают его, а не сравнивают этап сами.
# Время работы точки — местное, поэтому для регионов в другом часовом поясе
# понадобится колонка пояса у региона

CITY_SLUG_MAX_LENGTH = 40
PREPOSITIONAL_NAME_MAX_LENGTH = 120
COMMUNITY_URL_MAX_LENGTH = 200

# Адрес лендинга из строки браузера: только такие строки идут в запрос.
# Остальное (символ NUL, кириллица, точки) — сразу «не найдено»: NUL база
# не примет, и вместо страницы была бы ошибка 500
_SLUG_PATTERN = re.compile(rf"[a-z0-9-]{{1,{CITY_SLUG_MAX_LENGTH}}}")


class CityStage(StrEnum):
    # Donseller в городе ещё не работает: точки ждут, лендинг видит только админ
    SOON = "soon"
    # Набор продавцов: точки проверяем, лендинг открыт всем, акции раздают места
    RECRUITING = "recruiting"
    # «Открыт» (каталог и поиск) добавится вместе с каталогом. В базе VARCHAR
    # без CHECK: новое значение миграции не потребует


# Этапы, на которых город подключён: принимаем продавцов и показываем лендинг
CONNECTED_STAGES = frozenset({CityStage.RECRUITING})


class Region(Base):
    __tablename__ = "regions"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid7)
    name: Mapped[str] = mapped_column(String(100), unique=True)


class City(Base):
    __tablename__ = "cities"
    # Одноимённые города есть в разных регионах, в одном регионе — нет
    __table_args__ = (UniqueConstraint("region_id", "name", name="uq_cities_region_id_name"),)

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid7)
    region_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("regions.id"))
    name: Mapped[str] = mapped_column(String(100))
    # Адрес лендинга: donseller.ru/<slug>. Эти же имена — в резерве ссылок
    # на точки (catalog/domain/reserved_slugs.py), сверяет тест
    slug: Mapped[str] = mapped_column(String(CITY_SLUG_MAX_LENGTH), unique=True)
    # Название с предлогом для фраз: «Donseller в Горловке»
    prepositional_name: Mapped[str] = mapped_column(String(PREPOSITIONAL_NAME_MAX_LENGTH))
    stage: Mapped[CityStage]
    # Дата открытия, которую видят на лендинге. Открывает город админ, а не дата
    opening_date: Mapped[date | None]
    # Группа ВКонтакте и канал MAX города — кнопки на лендинге. Пусто — кнопки нет
    vk_url: Mapped[str | None] = mapped_column(String(COMMUNITY_URL_MAX_LENGTH))
    max_url: Mapped[str | None] = mapped_column(String(COMMUNITY_URL_MAX_LENGTH))


def is_city_connected(city: City) -> bool:
    return city.stage in CONNECTED_STAGES


# То же правило для запросов к базе
def connected_city_condition() -> ColumnElement[bool]:
    return City.stage.in_(sorted(CONNECTED_STAGES))


# Этап из формы админа
def parse_stage(raw_stage: str) -> CityStage:
    try:
        return CityStage(raw_stage)
    except ValueError:
        raise ValidationFailed([CityStageInvalid()]) from None


# Сменить этап. Повтор того же (двойное нажатие) ничего не меняет.
# Возвращает, изменился ли этап
def set_stage(city: City, stage: CityStage) -> bool:
    if city.stage == stage:
        return False
    city.stage = stage
    return True


# Город для списка выбора в формах
@dataclass(frozen=True)
class CityOption:
    id: uuid.UUID
    name: str
    is_connected: bool


async def list_city_options(session: AsyncSession) -> tuple[CityOption, ...]:
    rows = await session.execute(select(City.id, City.name, City.stage).order_by(City.name))
    return tuple(
        CityOption(id=city_id, name=name, is_connected=stage in CONNECTED_STAGES)
        for city_id, name, stage in rows
    )


# Город по id. Нет города или кривой id из адреса (None) — «город не найден».
# for_update — FOR NO KEY UPDATE: правка ждёт другую правку того же города,
# а точки с этим городом сохраняются как обычно (их внешнему ключу нужна
# только блокировка KEY SHARE, с ней эта не спорит)
async def find_city(
    session: AsyncSession, city_id: uuid.UUID | None, *, for_update: bool = False
) -> City:
    if city_id is None:
        raise CityNotFound()
    statement = select(City).where(City.id == city_id)
    if for_update:
        statement = statement.with_for_update(key_share=True)
    city = await session.scalar(statement)
    if city is None:
        raise CityNotFound()
    return city


# Город по адресу лендинга. Регистр не важен: телефон сам делает первую
# букву заглавной. Нет такого — None
async def find_city_by_slug(session: AsyncSession, raw_slug: str) -> City | None:
    slug = raw_slug.lower()
    if not _SLUG_PATTERN.fullmatch(slug):
        return None
    return await session.scalar(select(City).where(City.slug == slug))


# Подключённые города по алфавиту — для главной
async def list_connected_cities(session: AsyncSession) -> list[City]:
    return list(
        await session.scalars(select(City).where(connected_city_condition()).order_by(City.name))
    )


async def list_cities(session: AsyncSession) -> list[City]:
    return list(await session.scalars(select(City).order_by(City.name)))
