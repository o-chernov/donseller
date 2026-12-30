from enum import StrEnum


# События модуля catalog (имя — <модуль>.<факт в прошедшем времени>).
# Письмо о решении и публикация новых снимков выполняются независимо.
class CatalogEvent(StrEnum):
    PRODUCT_OPINION_REQUESTED = "catalog.product_opinion_requested"
    PHOTO_PUBLICATION_REQUESTED = "catalog.photo_publication_requested"
    TRADE_POINT_APPROVED = "catalog.trade_point_approved"
    TRADE_POINT_REJECTED = "catalog.trade_point_rejected"
    PRODUCT_REJECTED = "catalog.product_rejected"
