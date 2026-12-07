import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum

from sqlalchemy import ForeignKey, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column
from uuid6 import uuid7

from app.core.database import Base
from app.core.file_storage import file_url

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


class Photo(Base):
    __tablename__ = "photos"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid7)
    # Поставить к своему товару можно только фото, которое загрузил сам.
    # Аккаунт удалён — фото остаётся без хозяина, и его сотрёт уборка
    uploaded_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), index=True
    )
    # Размер большой копии: он нужен просмотру на весь экран
    width: Mapped[int]
    height: Mapped[int]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    # С какого момента фото нигде не используется; None — используется.
    # Новое фото ещё ни к чему не прикреплено. Отметку ведёт уборка
    # (features/delete_unused_photos)
    unused_since: Mapped[datetime | None] = mapped_column(index=True)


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


# Адрес копии по одному id, без запроса к базе
def photo_url(photo_id: uuid.UUID, size: PhotoSize) -> str:
    return file_url(photo_file_key(photo_id, size))


def photo_view(photo: Photo) -> PhotoView:
    return PhotoView(
        id=photo.id,
        small_url=photo_url(photo.id, PhotoSize.SMALL),
        medium_url=photo_url(photo.id, PhotoSize.MEDIUM),
        large_url=photo_url(photo.id, PhotoSize.LARGE),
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
            .where(Photo.id.in_(photo_ids), Photo.uploaded_by == user_id)
            .with_for_update(read=True, key_share=True)
        )
    }
    return [photos[photo_id] for photo_id in photo_ids if photo_id in photos]
