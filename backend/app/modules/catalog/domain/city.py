import uuid
from dataclasses import dataclass

from sqlalchemy import ForeignKey, String, UniqueConstraint, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column
from uuid6 import uuid7

from app.core.database import Base
from app.core.errors import ValidationFailed
from app.modules.catalog.domain.errors import CityRequired

# Справочник регионов и городов, где могут быть точки. Сейчас — города ДНР
# (заполняет миграция). Города других регионов РФ — новые строки, код не
# меняется. Время работы точки — местное, поэтому для регионов в другом
# часовом поясе понадобится колонка пояса у региона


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


# Город для списка выбора в формах
@dataclass(frozen=True)
class CityOption:
    id: uuid.UUID
    name: str


async def list_city_options(session: AsyncSession) -> tuple[CityOption, ...]:
    rows = await session.execute(select(City.id, City.name).order_by(City.name))
    return tuple(CityOption(id=city_id, name=name) for city_id, name in rows)


async def find_city_name(session: AsyncSession, city_id: uuid.UUID) -> str | None:
    return await session.scalar(select(City.name).where(City.id == city_id))


# Город из формы есть в справочнике — иначе ошибка поля «Город»
async def ensure_city_exists(session: AsyncSession, city_id: uuid.UUID) -> None:
    if await find_city_name(session, city_id) is None:
        raise ValidationFailed([CityRequired()])
