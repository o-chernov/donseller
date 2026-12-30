"""Намерение доставить или изъять снимок. У нескольких размещений одна работа."""

import uuid
from datetime import UTC, datetime

from sqlalchemy import ForeignKey, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base
from app.core.outbox import add_event
from app.modules.catalog.domain.errors import ModerationItemChanged
from app.modules.catalog.domain.events import CatalogEvent
from app.modules.catalog.domain.moderation import ModerationSubject, checked_photo_ids
from app.modules.photos.domain.photo import Photo, PhotoFileSource, usable_photo_condition


class PhotoPublication(Base):
    """Запись живёт до сверки всех размеров и защищает фото от плановой уборки.

    Пока задан attempt_id, next_attempt_at означает срок захвата. После сбоя
    это время очередной попытки, при остановке — время контрольного удаления.
    Падение процесса не оставляет вечной блокировки.
    """

    __tablename__ = "photo_publications"

    photo_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("photos.id"), primary_key=True)
    attempt_id: Mapped[uuid.UUID | None]
    next_attempt_at: Mapped[datetime] = mapped_column(index=True)
    failures: Mapped[int]
    created_at: Mapped[datetime]


def notify_publication(session: AsyncSession, photo_id: uuid.UUID) -> None:
    add_event(session, CatalogEvent.PHOTO_PUBLICATION_REQUESTED, {"photo_id": str(photo_id)})


async def request_publication(session: AsyncSession, photo_id: uuid.UUID, now: datetime) -> None:
    """Вызывать под блокировкой Photo. После снятия риска разбудить сверку.

    Контрольное удаление не должно задерживать разрешённую доставку.
    Активную попытку и задержку после технической ошибки сохраняем.
    """
    scheduled = await session.scalar(
        insert(PhotoPublication)
        .values(photo_id=photo_id, failures=0, next_attempt_at=now, created_at=now)
        .on_conflict_do_update(
            index_elements=[PhotoPublication.photo_id],
            set_={"next_attempt_at": now},
            where=(
                PhotoPublication.attempt_id.is_(None)
                & (PhotoPublication.failures == 0)
                & (PhotoPublication.next_attempt_at > now)
            ),
        )
        .returning(PhotoPublication.photo_id)
    )
    if scheduled:
        notify_publication(session, photo_id)


async def schedule_approved_photos(session: AsyncSession, subject: ModerationSubject) -> None:
    """В транзакции решения зафиксировать только новые снимки из проверенного состава."""
    ids = [uuid.UUID(value) for value in checked_photo_ids(subject.content)]
    if not ids:
        return
    # Даже уже доставленную копию могли изъять после открытия очереди.
    # Блокируем все строки в одном порядке до фиксации решения.
    rows = await session.execute(
        select(Photo.id, Photo.file_source)
        .where(
            Photo.id.in_(ids), Photo.uploaded_by == subject.seller_id, usable_photo_condition(),
            Photo.review_requested_at.is_(None),
        )
        .order_by(Photo.id)
        .with_for_update(key_share=True)
    )
    photos = rows.all()
    if len(photos) != len(ids):
        raise ModerationItemChanged()
    now = datetime.now(UTC)
    for photo_id, source in photos:
        if source == PhotoFileSource.TEMPORARY:
            await request_publication(session, photo_id, now)
