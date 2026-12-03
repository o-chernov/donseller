from enum import StrEnum


# События модуля catalog (имя — <модуль>.<факт в прошедшем времени>).
# Публикуются решения проверки, на которые реагирует подписчик — письмо
# продавцу. Об одобренном товаре письма нет, поэтому нет и события
class CatalogEvent(StrEnum):
    TRADE_POINT_APPROVED = "catalog.trade_point_approved"
    TRADE_POINT_REJECTED = "catalog.trade_point_rejected"
    PRODUCT_REJECTED = "catalog.product_rejected"
