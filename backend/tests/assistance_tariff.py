"""Временное назначение тарифа для тестов до запуска выдачи Pro."""

import uuid

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.product_by_photo.domain import access
from app.modules.seller_app.domain import photo_limits
from app.modules.seller_app.features.add_product import service as add_product
from app.modules.tariffs.domain.tariff import TARIFF_LIMITS, SellerTariff, Tariff


def use_pro(monkeypatch: pytest.MonkeyPatch, owner: uuid.UUID) -> None:
    """Подменить только источник тарифа продавца. Условия и квоты читаются из БД."""
    async def find_tariff(session: AsyncSession, seller_id: uuid.UUID) -> SellerTariff:
        tariff = Tariff.PRO if seller_id == owner else Tariff.FREE
        return SellerTariff(tariff, TARIFF_LIMITS[tariff])

    for module in (access, add_product, photo_limits):
        monkeypatch.setattr(module, "find_seller_tariff", find_tariff)
