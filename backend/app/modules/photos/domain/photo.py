import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum

from sqlalchemy import ColumnElement, ForeignKey, Index, func, or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column
from uuid6 import uuid7

from app.core.database import Base
from app.core.file_storage import PUBLIC_FILE_PREFIX, direct_file_url
from app.core.settings import settings

# Фото на сайте: кто загрузил, размер и адреса файлов. Чьё это фото — товара,
# точки, позже отзыва, — модуль не знает: там, где фото используют, хранят
# ссылку на него (product_photos, trade_point_photos, trade_points.avatar_photo_id)


# Копии одного фото. Новый размер — строка здесь и проход по готовым фото
class PhotoSize(StrEnum):
    # Списки: строка товара, миниатюры в шапке точки, аватарка
    SMALL = "small"
    # Карточки и плитки
    MEDIUM = "medium"
    # Просмотр на весь экран
    LARGE = "large"


# Наибольшая сторона копии в точках. Маленькое фото не увеличивается
PHOTO_MAX_SIDES = {PhotoSize.SMALL: 320, PhotoSize.MEDIUM: 640, PhotoSize.LARGE: 1600}
PHOTO_CONTENT_TYPE = "image/webp"
MAX_COPY_BYTES = 8 * 1024 * 1024


class PhotoFileSource(StrEnum):
    """Где читать все размеры снимка. Право просмотра определяется отдельно."""

    TEMPORARY = "temporary"
    # STORAGE и NULL относятся к старому закрытому пути photos/.
    STORAGE = "storage"
    PUBLISHED = "published"
    DELETING = "deleting"


class Photo(Base):
    __tablename__ = "photos"
    __table_args__ = (
        Index("ix_photos_review_requested_at", "review_requested_at",
              postgresql_where=text("review_requested_at IS NOT NULL")),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid7)
    # Поставить к своему товару можно только фото, которое загрузил сам.
    # Аккаунт удалён — фото остаётся без хозяина, и его сотрёт уборка
    uploaded_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), index=True
    )
    # Размер большой копии: он нужен просмотру на весь экран
    width: Mapped[int]
    height: Mapped[int]
    # У старых записей NULL означает прежнее файловое хранилище. Отсутствие
    # отдельного файла в БД не должно переключать временное фото на другой источник.
    file_source: Mapped[PhotoFileSource | None]
    # Только открытый вопрос по файлу. Не хранит причину, ответ модели и историю продавца.
    review_requested_at: Mapped[datetime | None]
    # Срочное изъятие относится ко всем размещениям, включая будущие.
    withdrawn_at: Mapped[datetime | None]
    withdrawn_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    # С какого момента фото нигде не используется; None — используется.
    # Новое фото ещё ни к чему не прикреплено. Отметку ведёт уборка
    # (features/delete_unused_photos)
    unused_since: Mapped[datetime | None] = mapped_column(index=True)

    @property
    def awaiting_delivery(self) -> bool:
        return self.file_source == PhotoFileSource.TEMPORARY and self.withdrawn_at is None

    @property
    def needs_publication(self) -> bool:
        """При прямой выдаче у прежнего объекта ещё нет проверенного адреса."""
        return self.awaiting_delivery or (
            settings.PUBLIC_MEDIA_URL is not None and self.file_source != PhotoFileSource.PUBLISHED
        )


def usable_photo_condition() -> ColumnElement[bool]:
    """Запретить новые привязки и чтение после начала удаления или изъятия."""
    return Photo.withdrawn_at.is_(None) & Photo.file_source.is_distinct_from(PhotoFileSource.DELETING)


async def check_ai_photos(
    session: AsyncSession, seller_id: uuid.UUID, photo_ids: Sequence[uuid.UUID],
) -> tuple[int, ...] | None:
    """Допуск к ИИ для всего набора. Пустой кортеж разрешает отправку.

    Для своих снимков вернём номера требующих разбора в порядке выбора.
    Если хотя бы один недоступен, не раскрываем даже наличие отметок.
    FOR SHARE удерживает решение до конца короткой транзакции допуска.
    Ручное заполнение и просмотр не требуют права передачи ИИ.
    """
    if not photo_ids:
        return ()
    rows = await session.execute(
        select(Photo.id, Photo.review_requested_at)
        .where(Photo.id.in_(photo_ids), Photo.uploaded_by == seller_id, usable_photo_condition())
        .order_by(Photo.id).with_for_update(read=True)
    )
    reviews = dict(rows.all())
    if len(reviews) != len(photo_ids):
        return None
    return tuple(index for index, photo_id in enumerate(photo_ids, 1) if reviews[photo_id] is not None)


async def request_photo_review(
    session: AsyncSession, seller_id: uuid.UUID, photo_ids: Sequence[uuid.UUID], now: datetime,
) -> None:
    """Пометить свои снимки под теми же блокировками, что и при одобрении."""
    photos = await session.scalars(
        select(Photo)
        .where(Photo.id.in_(photo_ids), Photo.uploaded_by == seller_id, usable_photo_condition())
        .order_by(Photo.id).with_for_update(key_share=True)
    )
    for photo in photos:
        if photo.review_requested_at is None or photo.review_requested_at < now:
            photo.review_requested_at = now


def unavailable_photo_condition() -> ColumnElement[bool]:
    """При переключении скрыть неперенесённые фото, в том числе с NULL."""
    if settings.PUBLIC_MEDIA_URL:
        return or_(Photo.file_source.is_distinct_from(PhotoFileSource.PUBLISHED), ~usable_photo_condition())
    return or_(Photo.file_source == PhotoFileSource.TEMPORARY, ~usable_photo_condition())


# Фото для страниц и API: адреса копий и размер большой
@dataclass(frozen=True)
class PhotoView:
    id: uuid.UUID
    small_url: str
    medium_url: str
    large_url: str
    width: int
    height: int


# Имя файла в хранилище. Его придумывает сервер: имя, с которым файл прислали,
# никуда не попадает
def photo_file_key(photo_id: uuid.UUID, size: PhotoSize) -> str:
    return f"photos/{photo_id}/{size}.webp"


def published_photo_key(photo_id: uuid.UUID, size: PhotoSize) -> str:
    return PUBLIC_FILE_PREFIX + photo_file_key(photo_id, size)


# Резервные пути приложения. Контекст страницы не даёт разрешения
# на публикацию байтов из БД или неподтверждённого старого файла.
PUBLIC_PHOTOS = "/media/public/photos"
PRIVATE_PHOTOS = "/account/media/photos"


def photo_url(photo_id: uuid.UUID, size: PhotoSize, *, published: bool = False, public: bool = False) -> str:
    if published and (url := direct_file_url(published_photo_key(photo_id, size))):
        return url
    path = PUBLIC_PHOTOS if public else PRIVATE_PHOTOS
    return f"{path}/{photo_id}/{size}.webp"


async def own_published_photo_ids(
    session: AsyncSession, seller_id: uuid.UUID, ids: Sequence[uuid.UUID],
) -> set[uuid.UUID]:
    """Форма с ошибкой возвращает введённые id. Не раскрывать адрес по чужому id."""
    if not ids or not settings.PUBLIC_MEDIA_URL:
        return set()
    return set(await session.scalars(
        select(Photo.id).where(
            Photo.id.in_(ids), Photo.uploaded_by == seller_id,
            Photo.file_source == PhotoFileSource.PUBLISHED, Photo.withdrawn_at.is_(None),
        )
    ))


def photo_view(photo: Photo, *, public: bool = False) -> PhotoView:
    published = photo.file_source == PhotoFileSource.PUBLISHED and photo.withdrawn_at is None
    return PhotoView(
        id=photo.id,
        small_url=photo_url(photo.id, PhotoSize.SMALL, published=published, public=public),
        medium_url=photo_url(photo.id, PhotoSize.MEDIUM, published=published, public=public),
        large_url=photo_url(photo.id, PhotoSize.LARGE, published=published, public=public),
        width=photo.width,
        height=photo.height,
    )


# Фото с этими id, которые загрузил этот человек, в том же порядке. Чужих
# и несуществующих в ответе нет — вызывающий сравнивает число. До конца
# транзакции найденные фото нельзя удалить (FOR KEY SHARE): уборка не сотрёт
# фото, пока его прикрепляют к товару. Другим запросам это не мешает
async def find_own_photos(
    session: AsyncSession, user_id: uuid.UUID, photo_ids: Sequence[uuid.UUID]
) -> list[Photo]:
    if not photo_ids:
        return []
    photos = {
        photo.id: photo
        for photo in await session.scalars(
            select(Photo)
            .where(Photo.id.in_(photo_ids), Photo.uploaded_by == user_id, usable_photo_condition())
            .with_for_update(read=True, key_share=True)
        )
    }
    return [photos[photo_id] for photo_id in photo_ids if photo_id in photos]
