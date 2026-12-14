from dataclasses import dataclass
from datetime import date

from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.cities.domain.city import list_connected_cities

# Главная: куда вести человека. Подключённых городов нет — главная как
# раньше, один — сразу его лендинг, несколько — список городов. Выбор
# города запоминать (cookie) понадобится со вторым городом: это ещё и правка
# политики конфиденциальности


@dataclass(frozen=True)
class HomeCity:
    name: str
    slug: str
    opening_date: date | None


async def list_home_cities(session: AsyncSession, today: date) -> tuple[HomeCity, ...]:
    return tuple(
        HomeCity(
            name=city.name,
            slug=city.slug,
            opening_date=(
                city.opening_date
                if city.opening_date is not None and city.opening_date >= today
                else None
            ),
        )
        for city in await list_connected_cities(session)
    )
