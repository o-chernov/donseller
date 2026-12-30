import uuid
from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.catalog.domain.photo_set import (
    MIN_PRODUCT_PHOTOS,
    MIN_TRADE_POINT_PHOTOS,
    PhotoLimits,
)
from app.modules.tariffs.domain.tariff import SellerTariff, find_seller_tariff

# Сколько фото нужно и можно продавцу сейчас. Здесь сходятся правило каталога
# (минимум) и тариф (максимум). Формы и сервисы спрашивают только эту функцию:
# переедет минимум в настройки админки или в Pro фото станет больше — изменится
# она, а не они


@dataclass(frozen=True)
class SellerPhotoLimits:
    product: PhotoLimits
    trade_point: PhotoLimits


async def find_photo_limits(session: AsyncSession, seller_id: uuid.UUID) -> SellerPhotoLimits:
    return photo_limits_for(await find_seller_tariff(session, seller_id))


def photo_limits_for(tariff: SellerTariff) -> SellerPhotoLimits:
    """Использовать уже известный тариф без второго запроса о подписке."""
    return SellerPhotoLimits(
        product=PhotoLimits(MIN_PRODUCT_PHOTOS, tariff.limits.max_product_photos),
        trade_point=PhotoLimits(MIN_TRADE_POINT_PHOTOS, tariff.limits.max_trade_point_photos),
    )
