import asyncio
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy.ext.asyncio import AsyncSession
from uuid6 import uuid7

from app.core.file_storage import FileStorageError, get_file_storage
from app.core.images import (
    ImageCopy,
    ImageUnreadable,
    fitted_size,
    make_webp_copies,
    read_jpeg_info,
)
from app.modules.photos.domain.errors import (
    PhotoFileTooLarge,
    PhotoFileUnreadable,
    PhotosTemporarilyUnavailable,
    PhotoTooSmall,
)
from app.modules.photos.domain.photo import PHOTO_MAX_SIDES, Photo, PhotoSize, photo_file_key

# Приём нового фото: какой файл подходит, какие копии сделать, где сохранить.
# Порядок для вызывающего: prepare_photo → add_photo и commit → save_photo_files.
# Строка в базе появляется раньше файлов: у каждого файла есть запись, и если
# запись в хранилище оборвётся, уборка сотрёт то, что успело сохраниться

# Наша страница присылает JPEG до 1600 точек по большей стороне — это около
# 0,5 МБ и 2,6 мегапикселя. Пределы — с запасом для других клиентов
MAX_FILE_MEGABYTES = 5
MAX_FILE_BYTES = MAX_FILE_MEGABYTES * 1024 * 1024
# Мегапиксели — это память при распаковке: до 30 МБ на фото
MAX_MEGAPIXELS = 8
# Проходов в прогрессивном JPEG обычно около десяти. Файл с сотнями проходов
# маленький, но надолго занимает процессор
MAX_SCANS = 50
# Короткая сторона большой копии: меньше — товар не разглядеть
MIN_SHORT_SIDE = 400

PHOTO_CONTENT_TYPE = "image/webp"


# Готовые копии нового фото
@dataclass(frozen=True)
class PreparedPhoto:
    copies: Mapping[PhotoSize, ImageCopy]


def photo_file_too_large() -> PhotoFileTooLarge:
    return PhotoFileTooLarge(max_megabytes=MAX_FILE_MEGABYTES, max_megapixels=MAX_MEGAPIXELS)


# Проверить файл и сделать копии. Всё, что видно без распаковки, проверяется
# до неё
async def prepare_photo(content: bytes) -> PreparedPhoto:
    if len(content) > MAX_FILE_BYTES:
        raise photo_file_too_large()
    try:
        info = await read_jpeg_info(content)
        if info.width * info.height > MAX_MEGAPIXELS * 1_000_000:
            raise photo_file_too_large()
        if info.scan_count > MAX_SCANS:
            raise PhotoFileUnreadable()
        large_size = fitted_size(info.width, info.height, PHOTO_MAX_SIDES[PhotoSize.LARGE])
        if min(large_size) < MIN_SHORT_SIDE:
            raise PhotoTooSmall(min_side=MIN_SHORT_SIDE)

        # Копии — от большей к меньшей
        sizes = sorted(PhotoSize, key=PHOTO_MAX_SIDES.__getitem__, reverse=True)
        copies = await make_webp_copies(content, [PHOTO_MAX_SIDES[size] for size in sizes])
    except ImageUnreadable as error:
        raise PhotoFileUnreadable() from error
    return PreparedPhoto(copies=dict(zip(sizes, copies, strict=True)))


# Запись о новом фото. Пока оно ни к чему не прикреплено. Коммитит вызвавший
# сервис — до записи файлов
def add_photo(
    session: AsyncSession, user_id: uuid.UUID, prepared: PreparedPhoto, now: datetime
) -> Photo:
    large_copy = prepared.copies[PhotoSize.LARGE]
    photo = Photo(
        id=uuid7(),
        uploaded_by=user_id,
        width=large_copy.width,
        height=large_copy.height,
        unused_since=now,
    )
    session.add(photo)
    return photo


# Записать копии в хранилище. Файлы идут по одному в одном потоке:
# загрузки не займут весь пул потоков, он нужен и входу на сайт
async def save_photo_files(photo_id: uuid.UUID, prepared: PreparedPhoto) -> None:
    try:
        await asyncio.to_thread(_save_files, photo_id, prepared)
    except FileStorageError as error:
        raise PhotosTemporarilyUnavailable() from error


def _save_files(photo_id: uuid.UUID, prepared: PreparedPhoto) -> None:
    storage = get_file_storage()
    for size, copy in prepared.copies.items():
        storage.save(photo_file_key(photo_id, size), copy.content, PHOTO_CONTENT_TYPE)
