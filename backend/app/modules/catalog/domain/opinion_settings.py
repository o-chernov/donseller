"""Настройки пилота каталога. Не используют тариф, квоты и модель заполнения."""

from dataclasses import dataclass

from sqlalchemy import CheckConstraint, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column

from app.core.ai_models import PROFILES, ModelKey, ModelProfile
from app.core.database import Base
from app.core.errors import AppError


class OpinionUnavailable(AppError):
    code = "CATALOG_OPINION_UNAVAILABLE"
    status_code = 409


class InvalidOpinionSettings(AppError):
    code = "CATALOG_INVALID_OPINION_SETTINGS"
    status_code = 400


class OpinionLimitReached(AppError):
    code = "CATALOG_OPINION_LIMIT_REACHED"
    status_code = 429


class OpinionSettings(Base):
    """Единственная строка создаётся миграцией. Модель однозначно задаёт провайдера."""

    __tablename__ = "product_opinion_settings"
    __table_args__ = (CheckConstraint("id = 1", name="singleton"),)

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=False)
    version: Mapped[int]
    enabled: Mapped[bool]
    model: Mapped[ModelKey]
    daily_limit: Mapped[int]


@dataclass(frozen=True)
class ReviewModels:
    """Отображение настроек не раскрывает ключ, адрес и идентификатор проекта."""

    ready: frozenset[ModelKey]

    def require(self, settings: OpinionSettings) -> ModelProfile:
        if not settings.enabled or settings.model not in self.ready:
            raise OpinionUnavailable()
        return next(item for item in PROFILES if item.key == settings.model)


async def opinion_settings(session: AsyncSession, *, lock: bool = False) -> OpinionSettings:
    """Блокировка сериализует изменение условий и выделение последней попытки."""
    statement = select(OpinionSettings).where(OpinionSettings.id == 1)
    if lock:
        statement = statement.with_for_update(key_share=True)
    return (await session.scalars(statement.execution_options(populate_existing=True))).one()
