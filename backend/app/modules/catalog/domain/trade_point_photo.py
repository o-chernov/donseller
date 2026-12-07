import uuid

from sqlalchemy import ForeignKey
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base
from app.modules.photos.domain.photo import Photo


# Фото точки и его место по порядку (0 — главное): вход, сама точка, внутри
class TradePointPhoto(Base):
    __tablename__ = "trade_point_photos"

    # Строки связи удаляет база вместе с точкой — в том числе когда точку
    # удаляет каскад от пользователя
    trade_point_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("trade_points.id", ondelete="CASCADE"), primary_key=True
    )
    # Без каскада: база не даст стереть фото, пока оно стоит у точки.
    # Индекс — уборка ищет, используется ли фото
    photo_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("photos.id"), primary_key=True, index=True
    )
    position: Mapped[int]

    photo: Mapped[Photo] = relationship(lazy="raise")
