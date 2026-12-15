import uuid
from datetime import date, datetime

from sqlalchemy import ForeignKey, func
from sqlalchemy.orm import Mapped, mapped_column
from uuid6 import uuid7

from app.core.database import Base

# Дата редакции политики обработки персональных данных. Меняется текст
# политики — меняется и дата: согласие хранит, с какой редакцией человек
# согласился. Эту же дату показывает страница /privacy
PRIVACY_POLICY_EDITION = date(2026, 12, 14)


# Согласие на обработку персональных данных. Записи только дополняются:
# новое согласие — новая строка
class PersonalDataConsent(Base):
    __tablename__ = "personal_data_consents"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid7)
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    policy_edition: Mapped[date]
    given_at: Mapped[datetime] = mapped_column(server_default=func.now())
