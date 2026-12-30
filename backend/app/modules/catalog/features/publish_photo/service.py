"""Доставка одобренных фото. Сеть и диск не держат транзакцию каталога."""

import asyncio
import logging
import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import worker_session
from app.core.file_storage import FileStorage, FileStorageError, StoredFileNotFound, get_file_storage
from app.modules.catalog.domain.photo_access import has_approved_placement
from app.modules.catalog.domain.photo_publication import PhotoPublication, request_publication
from app.modules.photos.domain.photo import (
    MAX_COPY_BYTES,
    PHOTO_CONTENT_TYPE,
    Photo,
    PhotoFileSource,
    PhotoSize,
    photo_file_key,
    published_photo_key,
)
from app.modules.photos.domain.temporary_photo_file import TemporaryPhotoFile

logger = logging.getLogger(__name__)

# Больше таймаута операций над одним размером. Каждый следующий шаг
# продлевает захват. Сверка подхватит оборванную попытку после истечения.
LEASE = timedelta(minutes=3)
# Таймаут не отменяет отправленный PUT. При изъятии и приостановке
# по сигналу риска повторяем удаление за пределами захвата и через сутки.
REMOVAL_CHECKS = (LEASE, timedelta(days=1))
RETRY_BATCH = 50


async def due_publications(now: datetime) -> list[uuid.UUID]:
    """Резервный запуск для потерянных сообщений, сбоев и зависших воркеров."""
    async with worker_session() as session:
        return list(await session.scalars(
            select(PhotoPublication.photo_id)
            .where(PhotoPublication.next_attempt_at <= now)
            .order_by(PhotoPublication.next_attempt_at, PhotoPublication.photo_id)
            .limit(RETRY_BATCH)
        ))


async def _lock(session: AsyncSession, photo_id: uuid.UUID) -> tuple[Photo | None, PhotoPublication | None]:
    # Единый порядок с одобрением и изъятием. После ожидания сети не используем
    # старое состояние из карты объектов SQLAlchemy.
    photo = await session.get(Photo, photo_id, with_for_update={"key_share": True}, populate_existing=True)
    job = await session.get(PhotoPublication, photo_id, populate_existing=True)
    return photo, job


def _matches(storage: FileStorage, key: str, content: bytes) -> bool:
    """После потери ответа сверить сами байты. Ошибка доступа не доказывает отсутствие."""
    try:
        return storage.read(key, MAX_COPY_BYTES) == content
    except StoredFileNotFound:
        return False


async def _allowed(session: AsyncSession, photo: Photo) -> bool:
    return (
        photo.awaiting_delivery and photo.review_requested_at is None and photo.uploaded_by is not None
        and await has_approved_placement(session, photo.id, photo.uploaded_by)
    )


async def _finish(
    session: AsyncSession, photo: Photo, job: PhotoPublication, publishing: bool, started_at: datetime,
) -> None:
    """Если связь исчезла без изъятия, оставить оригинальные копии владельцу."""
    if publishing:
        photo.file_source = PhotoFileSource.PUBLISHED
    if publishing or photo.withdrawn_at is not None:
        await session.execute(delete(TemporaryPhotoFile).where(TemporaryPhotoFile.photo_id == photo.id))
    stopped_at = photo.withdrawn_at or photo.review_requested_at
    if stopped_at is not None:
        # Учитываем начало, а не конец прохода. Первый размер мог быть
        # проверен до истечения захвата. Задание защищает id от уборки.
        for delay in REMOVAL_CHECKS:
            check_at = stopped_at + delay
            if started_at < check_at:
                job.attempt_id = None
                job.failures = 0
                job.next_attempt_at = check_at
                return
    await session.delete(job)


def _retry_later(job: PhotoPublication) -> None:
    job.failures += 1
    job.attempt_id = None
    delay = min(2 ** min(job.failures - 1, 6), 60)
    job.next_attempt_at = datetime.now(UTC) + timedelta(minutes=delay)


async def _late_write(session: AsyncSession, photo: Photo, job: PhotoPublication | None) -> None:
    """Запоздалый PUT мог завершиться уже после удаления этого размера.

    Не даём параллельной уборке подтвердить неполный результат. Для изъятия
    сверяем все размеры заново, даже если предыдущая сверка уже завершилась.
    """
    if await _allowed(session, photo) or (not photo.awaiting_delivery and photo.withdrawn_at is None):
        return
    now = datetime.now(UTC)
    if job is None:
        await request_publication(session, photo.id, now)
    else:
        job.attempt_id = None
        job.next_attempt_at = now


def _copies(photo_id: uuid.UUID, withdrawn: bool) -> list[tuple[PhotoSize, str]]:
    """При изъятии убрать сначала публичные, затем и прежние закрытые ключи."""
    copies = [(size, published_photo_key(photo_id, size)) for size in PhotoSize]
    if withdrawn:
        copies.extend((size, photo_file_key(photo_id, size)) for size in PhotoSize)
    return copies


async def publish_photo(photo_id: uuid.UUID) -> None:
    """Захватить снимок и сверить актуальное решение перед каждой операцией.

    Первая попытка опирается на подтверждение PUT. После сбоя сначала читаем
    объект. Даже между GET и PUT заново проверяем изъятие и версию заявки.
    """
    async with worker_session() as session:
        photo, job = await _lock(session, photo_id)
        started_at = datetime.now(UTC)
        if photo is None or job is None or job.next_attempt_at > started_at:
            return
        if photo.file_source != PhotoFileSource.TEMPORARY and photo.withdrawn_at is None:
            await session.delete(job)
            await session.commit()
            return
        retry = job.attempt_id is not None or job.failures > 0
        attempt = job.attempt_id = uuid.uuid4()
        publishing = await _allowed(session, photo)
        withdrawn = photo.withdrawn_at is not None
        copies = _copies(photo_id, withdrawn)
        check_existing = retry
        while copies:
            size, key = copies[0]
            content = None
            if publishing:
                content = await session.scalar(
                    select(TemporaryPhotoFile.content).where(
                        TemporaryPhotoFile.photo_id == photo_id, TemporaryPhotoFile.size == size
                    )
                )
            job.next_attempt_at = datetime.now(UTC) + LEASE
            await session.commit()
            failed = False
            complete = True
            try:
                storage = get_file_storage()
                if not publishing:
                    await asyncio.to_thread(storage.delete_and_verify, key)
                elif not content:
                    raise FileStorageError("Нет временной копии")
                elif check_existing:
                    complete = await asyncio.to_thread(_matches, storage, key, content)
                else:
                    await asyncio.to_thread(storage.save, key, content, PHOTO_CONTENT_TYPE)
            except FileStorageError:
                failed = True

            photo, job = await _lock(session, photo_id)
            if photo is None:
                return
            if job is None or job.attempt_id != attempt:
                if publishing and not check_existing:
                    await _late_write(session, photo, job)
                    await session.commit()
                return
            if job.next_attempt_at <= datetime.now(UTC):
                # Сверка уже может перехватить работу. Не подтверждать старую попытку.
                return
            allowed = await _allowed(session, photo)
            if publishing != allowed or withdrawn != (photo.withdrawn_at is not None):
                # Связи изменились во время сети. Проверить заново и размеры,
                # которые уже успели записать или удалить, даже при потере ответа.
                publishing = allowed
                withdrawn = photo.withdrawn_at is not None
                copies = _copies(photo_id, withdrawn)
                check_existing = retry = True
            elif failed:
                _retry_later(job)
                await session.commit()
                logger.warning("Повторная сверка фото %s после ошибки доставки, попытка %s", photo_id, job.failures)
                return
            elif complete:
                copies.pop(0)
                check_existing = retry
            else:
                check_existing = False  # GET подтвердил необходимость PUT.
        await _finish(session, photo, job, publishing, started_at)
        await session.commit()
