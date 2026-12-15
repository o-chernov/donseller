"""Стратегии упорядочивают товары внутри группы наличия. Запросом владеет сервис."""

from abc import ABC, abstractmethod
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from sqlalchemy import ColumnElement

from app.modules.catalog.domain.product import Product
from app.modules.catalog.domain.storefront import in_stock_condition


class StorefrontOrder(StrEnum):
    NEWEST = "newest"
    PRICE_ASC = "price_asc"
    PRICE_DESC = "price_desc"


class StorefrontOrderingStrategy(ABC):
    @abstractmethod
    def order_terms(self) -> tuple[ColumnElement[Any], ...]:
        """Вернуть только внутренние ключи ORDER BY без фильтров, id и LIMIT."""
        ...


class NewestFirst(StorefrontOrderingStrategy):
    def order_terms(self) -> tuple[ColumnElement[Any], ...]:
        """Новые товары первыми по Product.created_at. Правка не меняет дату создания."""
        return (Product.created_at.desc(),)


@dataclass(frozen=True)
class ByPrice(StorefrontOrderingStrategy):
    descending: bool

    def order_terms(self) -> tuple[ColumnElement[Any], ...]:
        """Упорядочить по числовому Product.price в выбранном направлении."""
        return (Product.price.desc() if self.descending else Product.price.asc(),)


# В адресе принимаются только ключи этого набора. Направление цены — параметр.
STOREFRONT_ORDERINGS: dict[StorefrontOrder, StorefrontOrderingStrategy] = {
    StorefrontOrder.NEWEST: NewestFirst(),
    StorefrontOrder.PRICE_ASC: ByPrice(descending=False),
    StorefrontOrder.PRICE_DESC: ByPrice(descending=True),
}


def storefront_order_terms(order: StorefrontOrder) -> tuple[ColumnElement[Any], ...]:
    """Один полный порядок на сайте и в предпросмотре. Стратегия управляет только серединой."""
    strategy = STOREFRONT_ORDERINGS[order]
    return (in_stock_condition().desc(), *strategy.order_terms(), Product.id.desc())
