import logging
import uuid
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import Any, Protocol

from sqlalchemy import Index, String, func, select, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column
from uuid6 import uuid7

from app.core.database import Base, worker_session

logger = logging.getLogger(__name__)

# Сколько событий ретранслятор переносит за один запуск
RELAY_BATCH_SIZE = 100


# Transactional outbox: событие пишется в той же транзакции, что и данные.
# API с брокером не работает — события из таблицы в RabbitMQ переносит
# ретранслятор на воркере. В событии — только идентификаторы, без секретов
class OutboxEvent(Base):
    __tablename__ = "outbox_events"
    # Ретранслятор ищет только неотправленные события
    __table_args__ = (
        Index(
            "ix_outbox_events_unpublished",
            "created_at",
            postgresql_where=text("published_at IS NULL"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid7)
    name: Mapped[str] = mapped_column(String(100))
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    published_at: Mapped[datetime | None]


# Записать событие в текущую транзакцию. Коммитит сервис, который его вызвал
def add_event(session: AsyncSession, name: str, payload: dict[str, Any]) -> None:
    session.add(OutboxEvent(name=name, payload=payload))


# Подписчик — задача Celery: ретранслятор ставит её в очередь
class EventSubscriber(Protocol):
    def apply_async(self, *, kwargs: dict[str, Any]) -> Any: ...


# Перенести неотправленные события подписчикам. Каждое событие — своя
# транзакция: строка блокируется (FOR UPDATE SKIP LOCKED), задачи ставятся
# в очередь, событие отмечается отправленным. Если постановка в очередь
# упала, событие останется неотправленным и уйдёт при следующем запуске
async def relay_outbox_events(subscribers: Mapping[str, Sequence[EventSubscriber]]) -> int:
    relayed = 0
    async with worker_session() as session:
        for _ in range(RELAY_BATCH_SIZE):
            event = await session.scalar(
                select(OutboxEvent)
                .where(OutboxEvent.published_at.is_(None))
                .order_by(OutboxEvent.created_at)
                .limit(1)
                .with_for_update(skip_locked=True)
            )
            if event is None:
                break

            event_subscribers = subscribers.get(event.name, ())
            if not event_subscribers:
                logger.warning("У события %s нет подписчиков", event.name)
            for subscriber in event_subscribers:
                subscriber.apply_async(kwargs=event.payload)

            event.published_at = datetime.now(UTC)
            await session.commit()
            relayed += 1
    return relayed
