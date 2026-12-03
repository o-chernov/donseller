import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import time
from enum import StrEnum
from typing import Any

from app.modules.catalog.domain.errors import OpeningHoursInvalid

# Время работы точки по дням недели, в местном времени точки (не UTC:
# «с 8 до 17» — это время на часах у прилавка). Хранится в JSONB:
#   {"mon": [{"opens": "08:00", "closes": "17:00"}], …, "sun": []}
# Пустой список — выходной. День — список интервалов: форма пока задаёт один,
# а перерыв на обед добавится без смены формата. «00:00» в конце интервала —
# «до полуночи», 00:00–00:00 — круглосуточно


class Weekday(StrEnum):
    MON = "mon"
    TUE = "tue"
    WED = "wed"
    THU = "thu"
    FRI = "fri"
    SAT = "sat"
    SUN = "sun"


# Порядок дней совпадает с datetime.weekday(): 0 — понедельник
WEEKDAYS: tuple[Weekday, ...] = tuple(Weekday)

# Время из формы — строго ЧЧ:ММ: «25:99» и «8.00» не проходят
_TIME_PATTERN = re.compile(r"([01]\d|2[0-3]):[0-5]\d")
_MIDNIGHT = time(0, 0)


@dataclass(frozen=True)
class TimeInterval:
    opens: time
    closes: time

    # Закрытие в 00:00 — «до полуночи», а 00:00–00:00 — круглосуточно
    @property
    def is_round_the_clock(self) -> bool:
        return self.opens == _MIDNIGHT and self.closes == _MIDNIGHT


# Один день из формы, как его прислал браузер: выходной или время строками
@dataclass(frozen=True)
class DayInput:
    is_closed: bool = False
    opens: str = ""
    closes: str = ""


@dataclass(frozen=True)
class WeeklyHours:
    # Семь дней с понедельника, у каждого — интервалы работы
    days: tuple[tuple[TimeInterval, ...], ...]

    def for_weekday(self, weekday: Weekday) -> tuple[TimeInterval, ...]:
        return self.days[WEEKDAYS.index(weekday)]

    def has_working_day(self) -> bool:
        return any(self.days)

    def to_json(self) -> dict[str, list[dict[str, str]]]:
        return {
            weekday.value: [
                {"opens": interval.opens.strftime("%H:%M"), "closes": interval.closes.strftime("%H:%M")}
                for interval in intervals
            ]
            for weekday, intervals in zip(WEEKDAYS, self.days, strict=True)
        }

    # Из базы: данные туда попадают только после проверки, поэтому
    # недостающий день считается выходным, а не ошибкой
    @classmethod
    def from_json(cls, data: dict[str, Any]) -> "WeeklyHours":
        return cls(
            days=tuple(
                tuple(
                    TimeInterval(time.fromisoformat(item["opens"]), time.fromisoformat(item["closes"]))
                    for item in data.get(weekday.value, [])
                )
                for weekday in WEEKDAYS
            )
        )

    # Дни для формы: выходной или время строками
    def to_input(self) -> tuple[DayInput, ...]:
        return tuple(
            DayInput(
                is_closed=not intervals,
                opens=intervals[0].opens.strftime("%H:%M") if intervals else "",
                closes=intervals[0].closes.strftime("%H:%M") if intervals else "",
            )
            for intervals in self.days
        )


def _parse_time(value: str) -> time | None:
    if not _TIME_PATTERN.fullmatch(value):
        return None
    return time.fromisoformat(value)


# Неделя из формы: семь дней с понедельника. Ошибка — в первом неверном дне
# (параметр day): время не ЧЧ:ММ, не указано или «до» не позже «с».
# Переход через полночь («с 20:00 до 02:00») пока не принимаем
def parse_weekly_hours(days_input: Sequence[DayInput]) -> WeeklyHours:
    if len(days_input) != len(WEEKDAYS):
        raise OpeningHoursInvalid(day=WEEKDAYS[0].value)

    days: list[tuple[TimeInterval, ...]] = []
    for weekday, day in zip(WEEKDAYS, days_input, strict=True):
        if day.is_closed:
            days.append(())
            continue
        opens = _parse_time(day.opens.strip())
        closes = _parse_time(day.closes.strip())
        if opens is None or closes is None:
            raise OpeningHoursInvalid(day=weekday.value)
        if closes != _MIDNIGHT and closes <= opens:
            raise OpeningHoursInvalid(day=weekday.value)
        days.append((TimeInterval(opens, closes),))
    return WeeklyHours(days=tuple(days))
