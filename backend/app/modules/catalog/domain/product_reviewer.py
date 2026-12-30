"""Второе мнение о поданной редакции. Решение проверяющего остаётся отдельным."""

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from enum import StrEnum

from app.modules.catalog.domain.moderation import RejectionReason

# При изменении правил новая редакция не должна использовать прежнюю оценку.
RULES_VERSION = 1
TEXT_FIELDS = ("name", "brand", "origin", "description")


class Recommendation(StrEnum):
    CLEAR = "clear"
    RISK = "risk"
    UNCERTAIN = "uncertain"


class SignalReason(StrEnum):
    PROHIBITED = RejectionReason.PROHIBITED_GOODS
    MISLEADING = RejectionReason.MISLEADING_INFO
    UNCLEAR = RejectionReason.UNCLEAR_TEXT
    CONTACTS = RejectionReason.CONTACTS_IN_TEXT
    OFFENSIVE = RejectionReason.OFFENSIVE_TEXT
    POOR_PHOTO = RejectionReason.POOR_PHOTO
    MISMATCH = RejectionReason.PHOTO_MISMATCH
    ADVERTISING = RejectionReason.CONTACTS_ON_PHOTO
    BORROWED = RejectionReason.SOMEONE_ELSES_PHOTO
    PERSONAL_DATA = "personal_data"


_COMMON = (SignalReason.PROHIBITED, SignalReason.MISLEADING, SignalReason.PERSONAL_DATA)
TEXT_REASONS = (*_COMMON, SignalReason.UNCLEAR, SignalReason.CONTACTS, SignalReason.OFFENSIVE)
PHOTO_REASONS = (*_COMMON, SignalReason.POOR_PHOTO, SignalReason.MISMATCH, SignalReason.ADVERTISING, SignalReason.BORROWED)


@dataclass(frozen=True)
class ReviewRequest:
    """Только поля проверки каталога и все снимки в порядке заявки. Без данных владельца."""

    fields: dict[str, str] = field(repr=False)
    photos: tuple[bytes, ...] = field(repr=False)


@dataclass(frozen=True)
class ReviewSignal:
    reason: SignalReason
    target: str
    index: int | None


@dataclass(frozen=True)
class Opinion:
    recommendation: Recommendation
    signals: tuple[ReviewSignal, ...]
    checked_fields: tuple[str, ...]
    checked_photos: tuple[int, ...]


class ProductReviewer(ABC):
    @abstractmethod
    def review(self, request: ReviewRequest) -> Opinion:
        """Получить одну оценку. Исполнителю недоступны товар, БД и действия модератора."""
        raise NotImplementedError


def validate_opinion(opinion: Opinion, request: ReviewRequest) -> None:
    """Запрещаем частичную оценку, неизвестные поля, цитаты и противоречивые выводы."""
    if (
        not isinstance(opinion, Opinion) or not isinstance(opinion.recommendation, Recommendation)
        or not isinstance(opinion.signals, tuple)
        or not isinstance(opinion.checked_fields, tuple) or not isinstance(opinion.checked_photos, tuple)
        or not all(type(item) is str for item in opinion.checked_fields)
        or not all(type(number) is int for number in opinion.checked_photos)
        or sorted(opinion.checked_fields) != sorted(request.fields)
        or sorted(opinion.checked_photos) != list(range(1, len(request.photos) + 1))
        or bool(opinion.signals) != (opinion.recommendation == Recommendation.RISK)
    ):
        raise ValueError("Неполная оценка товара")
    for signal in opinion.signals:
        if not isinstance(signal, ReviewSignal) or not isinstance(signal.reason, SignalReason) or type(signal.target) is not str:
            raise ValueError("Неизвестный сигнал")
        if signal.target == "photo":
            if (
                type(signal.index) is not int or not 1 <= signal.index <= len(request.photos)
                or signal.reason not in PHOTO_REASONS
            ):
                raise ValueError("Неверный сигнал по фотографии")
        elif signal.target not in request.fields or signal.index is not None or signal.reason not in TEXT_REASONS:
            raise ValueError("Неверный сигнал по полю")
