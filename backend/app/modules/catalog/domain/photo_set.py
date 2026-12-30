import uuid
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Protocol

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError, ValidationFailed
from app.core.identifiers import parse_uuid
from app.modules.catalog.domain.errors import (
    AvatarNotSquare,
    AvatarUnavailable,
    PhotosRequired,
    PhotoUnavailable,
    TooManyPhotos,
)
from app.modules.photos.domain.photo import Photo, find_own_photos

# Набор фото товара или точки: сколько их нужно, какие можно поставить
# и в каком порядке они стоят. Первое — главное. Сами фото — модуль photos

# Сколько фото нужно самое меньшее. Сколько можно, решает тариф. Оба числа
# сходятся в find_photo_limits (seller_app/domain/photo_limits.py): захотим
# менять их в админке — поменяется только она
MIN_PRODUCT_PHOTOS = 1
MIN_TRADE_POINT_PHOTOS = 1


@dataclass(frozen=True)
class PhotoLimits:
    min_count: int
    max_count: int


# Фото на своём месте у товара или точки: строка product_photos
# или trade_point_photos
class PhotoLink(Protocol):
    photo_id: uuid.UUID
    photo: Photo
    position: int


# Фото из формы: id по порядку, без повторов, в пределах. Кривой id — та же
# ошибка, что у недоступного фото: действие одно — загрузить заново
def parse_photo_ids(
    raw_photo_ids: Iterable[str], limits: PhotoLimits, errors: list[AppError]
) -> tuple[uuid.UUID, ...]:
    # Словарь, а не список: порядок тот же, повторы отпадают сами
    photo_ids: dict[uuid.UUID, None] = {}
    for raw_photo_id in raw_photo_ids:
        photo_id = parse_uuid(raw_photo_id)
        if photo_id is None:
            errors.append(PhotoUnavailable())
            return ()
        photo_ids[photo_id] = None
    if len(photo_ids) < limits.min_count:
        errors.append(PhotosRequired(min_count=limits.min_count))
    elif len(photo_ids) > limits.max_count:
        errors.append(TooManyPhotos(max_count=limits.max_count))
    return tuple(photo_ids)


# Аватарка из формы: id или пусто
def parse_avatar_photo_id(raw_photo_id: str, errors: list[AppError]) -> uuid.UUID | None:
    photo_id = parse_uuid(raw_photo_id)
    if photo_id is None and raw_photo_id:
        errors.append(AvatarUnavailable())
    return photo_id


# Фото для записи по id из формы, в том же порядке. Чужое, стёртое уборкой
# или несуществующее — ошибка поля «Фото»
async def find_photos_to_place(
    session: AsyncSession, seller_id: uuid.UUID, photo_ids: Sequence[uuid.UUID]
) -> list[Photo]:
    photos = await find_own_photos(session, seller_id, photo_ids)
    if len(photos) != len(photo_ids):
        raise ValidationFailed([PhotoUnavailable()])
    return photos


# Аватарка по id из формы: своя и квадратная. Квадрат вырезает окно
# на странице, а проверяет сервер: вытянутую картинку круг обрезал бы как попало
async def find_avatar_to_place(
    session: AsyncSession, seller_id: uuid.UUID, photo_id: uuid.UUID | None
) -> Photo | None:
    if photo_id is None:
        return None
    photos = await find_own_photos(session, seller_id, [photo_id])
    if not photos:
        raise ValidationFailed([AvatarUnavailable()])
    if photos[0].width != photos[0].height:
        raise ValidationFailed([AvatarNotSquare()])
    return photos[0]


# Расставить фото по порядку. У фото, которое уже стояло, строка связи
# прежняя — меняется только место; убранные строки удалит SQLAlchemy
def arrange_photo_links[LinkType: PhotoLink](
    current_links: Sequence[LinkType], photos: Sequence[Photo], link_type: type[LinkType]
) -> list[LinkType]:
    links_by_photo = {link.photo_id: link for link in current_links}
    arranged_links = [
        links_by_photo.get(photo.id) or link_type(photo_id=photo.id, photo=photo)  # type: ignore[call-arg]
        for photo in photos
    ]
    for position, link in enumerate(arranged_links):
        link.position = position
    return arranged_links


def photo_order(links: Sequence[PhotoLink]) -> list[uuid.UUID]:
    return [link.photo_id for link in links]


def editable_photo_ids(links: Sequence[PhotoLink]) -> tuple[str, ...]:
    """Изъятый снимок остаётся в составе решения до правки, но не в форме."""
    return tuple(str(link.photo_id) for link in links if link.photo.withdrawn_at is None)


# Фото для проверки модератором: какие они, а не как стоят. Перестановку
# проверять незачем, поэтому порядок в сравнении не участвует
def moderated_photo_ids(links: Sequence[PhotoLink]) -> list[str]:
    return sorted(str(link.photo_id) for link in links)
