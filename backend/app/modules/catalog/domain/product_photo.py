import uuid

from sqlalchemy import ForeignKey
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base
from app.modules.photos.domain.photo import Photo


# Фото товара и его место по порядку (0 — главное)
class ProductPhoto(Base):
    __tablename__ = "product_photos"

    # Строки связи удаляет база вместе с товаром — в том числе когда товар
    # удаляет каскад от точки или пользователя
    product_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("products.id", ondelete="CASCADE"), primary_key=True
    )
    # Без каскада: база не даст стереть фото, пока оно стоит у товара.
    # Индекс — уборка ищет, используется ли фото
    photo_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("photos.id"), primary_key=True, index=True
    )
    position: Mapped[int]

    photo: Mapped[Photo] = relationship(lazy="raise")
