"""Отчёт кабинета. Стратегия знает только количества одной точки за один месяц."""

from abc import ABC, abstractmethod
from collections.abc import Mapping
from dataclasses import dataclass

from app.modules.catalog.domain.phone_reveal_count import PhoneRevealSource


@dataclass(frozen=True)
class PhoneRevealMetric:
    """Подпись и склонение по ключу выбирает шаблон."""

    key: str
    count: int


class PhoneRevealSummaryStrategy(ABC):
    @abstractmethod
    def summarize(
        self, counts_by_source: Mapping[PhoneRevealSource, int]
    ) -> tuple[PhoneRevealMetric, ...]:
        """Построить показатели без записи в БД и без изменения входных данных."""
        ...


class MonthlyTotal(PhoneRevealSummaryStrategy):
    def summarize(
        self, counts_by_source: Mapping[PhoneRevealSource, int]
    ) -> tuple[PhoneRevealMetric, ...]:
        """Один показатель total по всем источникам. Для пустого месяца вернуть ноль."""
        return (PhoneRevealMetric(key="total", count=sum(counts_by_source.values())),)
