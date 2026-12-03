from enum import StrEnum

from app.modules.catalog.domain.trade_point import (
    can_open_trade_point,
    ensure_can_open_trade_point,
)
from app.modules.seller_app.domain.errors import EmailNotConfirmed

# Может ли продавец открыть точку сейчас. Одно правило для страницы
# (объяснение вместо формы, замок «Pro» у кнопки «Ещё точка») и для
# сохранения формы. Предел точек даёт тариф (модуль tariffs), сравнение
# с ним — правило каталога


class OpeningBlock(StrEnum):
    EMAIL_NOT_CONFIRMED = "email_not_confirmed"
    LIMIT_REACHED = "limit_reached"


def find_opening_block(
    is_email_verified: bool, open_count: int, max_trade_points: int
) -> OpeningBlock | None:
    if not is_email_verified:
        return OpeningBlock.EMAIL_NOT_CONFIRMED
    if not can_open_trade_point(open_count, max_trade_points):
        return OpeningBlock.LIMIT_REACHED
    return None


def ensure_can_open(is_email_verified: bool, open_count: int, max_trade_points: int) -> None:
    if not is_email_verified:
        raise EmailNotConfirmed()
    ensure_can_open_trade_point(open_count, max_trade_points)
