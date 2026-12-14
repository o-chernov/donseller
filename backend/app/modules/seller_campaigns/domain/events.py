from enum import StrEnum


# События акций для продавцов (имя — <модуль>.<факт в прошедшем времени>).
# На оба реагирует подписчик — письмо продавцу
class SellerCampaignEvent(StrEnum):
    # За продавцом закреплено место
    PLACE_AWARDED = "seller_campaigns.place_awarded"
    # Акцию удалили — место продавца больше не действует
    CAMPAIGN_CANCELLED = "seller_campaigns.campaign_cancelled"
