"""Условия заполнения карточки, независимые от способа получения подписки."""

from dataclasses import dataclass

from sqlalchemy import ForeignKey
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base
from app.modules.tariffs.domain.tariff import Tariff


class TariffPolicyRow(Base):
    """Одна строка на тариф. Срок и источник назначения сюда не входят."""

    __tablename__ = "product_assistance_policies"

    tariff: Mapped[Tariff] = mapped_column(primary_key=True)
    settings_id: Mapped[int] = mapped_column(ForeignKey("product_assistance_settings.id"))
    photo_allowed: Mapped[bool]
    max_photos: Mapped[int]
    voice_allowed: Mapped[bool]
    max_photos_with_voice: Mapped[int]
    daily_fill_limit: Mapped[int]


@dataclass(frozen=True)
class TariffPolicy:
    """Условия одного тарифа в настройках помощника.

    photo_allowed относится к запросу без аудио. voice_allowed разрешает
    диктовку, в том числе без фото. Нулевой max_photos_with_voice запрещает
    только вложения к записи. Числа сохраняются и при выключенном доступе.
    Дневной лимит общий для всех точек одного продавца.
    """

    tariff: Tariff
    photo_allowed: bool
    max_photos: int
    voice_allowed: bool
    max_photos_with_voice: int
    daily_fill_limit: int
