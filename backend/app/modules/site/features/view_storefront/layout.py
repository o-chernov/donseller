"""Компоновка веб-страницы. Здесь нет запросов, проверки владельца и решения о публикации."""

from abc import ABC, abstractmethod
from dataclasses import dataclass
from enum import StrEnum

from app.modules.site.features.view_storefront.service import StorefrontData


class StorefrontBlock(StrEnum):
    COVER = "cover"
    SHOP = "shop"
    BANNER = "banner"
    CATALOG = "catalog"


@dataclass(frozen=True)
class StorefrontComposition:
    """Шаблон из кода и порядок подготовленных блоков. Адрес и права задаёт вход."""

    template: str
    blocks: tuple[StorefrontBlock, ...]


class StorefrontLayout(ABC):
    @abstractmethod
    def compose(self, data: StorefrontData) -> StorefrontComposition:
        """Расположить уже доступные блоки без загрузки дополнительных данных."""
        ...


class BalanceLayout(StorefrontLayout):
    def compose(self, data: StorefrontData) -> StorefrontComposition:
        """Компактная обложка, магазин, афиша и каталог. Нет материала — нет блока.

        Фрагмент site/templates/storefront/balance.html используется также
        внутри закрытого предпросмотра. Оболочка управляет действиями посетителя.
        """
        blocks = []
        if data.cover:
            blocks.append(StorefrontBlock.COVER)
        blocks.append(StorefrontBlock.SHOP)
        if data.banner:
            blocks.append(StorefrontBlock.BANNER)
        blocks.append(StorefrontBlock.CATALOG)
        return StorefrontComposition("site/templates/storefront/balance.html", tuple(blocks))


# Единый выбор для публичного входа и предпросмотра. При появлении Pro
# здесь учитывается тариф владельца точки, даже если покупатель не вошёл.
STOREFRONT_LAYOUT: StorefrontLayout = BalanceLayout()
