"""Общий часовой пояс текущих городов. Серверные моменты остаются в UTC."""

from datetime import UTC, date, datetime, time, timedelta, timezone

# Время в Донецке и городах ДНР совпадает с московским.
# Летнего времени в Москве нет с 2014 года.
DISPLAY_TIMEZONE = timezone(timedelta(hours=3))


def local_day_start_utc(day: date) -> datetime:
    """Вернуть местную полночь заданной даты как момент UTC с часовым поясом.

    Одна граница для календарных дат афиши и первого числа отчётного месяца.
    Часовой пояс сервера или браузера на неё не влияет.
    """
    return datetime.combine(day, time.min, tzinfo=DISPLAY_TIMEZONE).astimezone(UTC)
