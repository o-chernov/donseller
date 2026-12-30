"""Временные связи задания с принадлежащими продавцу снимками."""

import uuid

from sqlalchemy import ForeignKey, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


class JobPhoto(Base):
    """Фото защищено от уборки ровно до завершения задания. Порядок задаёт продавец."""

    __tablename__ = "product_assistance_job_photos"
    __table_args__ = (UniqueConstraint("job_id", "position"),)

    job_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("product_assistance_jobs.id", ondelete="CASCADE"), primary_key=True
    )
    photo_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("photos.id"), primary_key=True, index=True)
    position: Mapped[int]
