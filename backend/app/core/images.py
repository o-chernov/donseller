import asyncio
import io
import os
from collections.abc import AsyncGenerator, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass

from PIL import Image, ImageOps

# Работа с картинками: узнать размер JPEG и сделать его уменьшенные копии
# в WebP. Прокладка к библиотеке Pillow — больше она не используется нигде
# (проверяет tests/test_architecture.py). Типы и ошибки Pillow наружу
# не выходят: сменить библиотеку — переписать только этот файл

# Качество WebP: на глаз от исходника не отличить, файл в несколько раз легче
_WEBP_QUALITY = 80

# Сколько частей может быть в заголовке JPEG: таблицы, EXIF, цветовой профиль.
# В фото с телефона их десятка два
_MAX_HEADER_PARTS = 300

# Сколько картинок обрабатывается одновременно: по одной на ядро. Больше —
# не быстрее, а памяти нужно больше. На сервере мощнее мест само станет больше
_processing_slots = asyncio.Semaphore(os.process_cpu_count() or 1)
# Сколько ждать свободного места, прежде чем попросить повторить позже
SLOT_WAIT_SECONDS = 20


# Файл — не JPEG, повреждён или обрывается
class ImageUnreadable(Exception):
    pass


# Все места заняты дольше SLOT_WAIT_SECONDS
class ImageProcessingBusy(Exception):
    pass


# Что известно о JPEG до распаковки: размеры и число проходов (сканов).
# Обычный файл — один проход, прогрессивный — около десяти
@dataclass(frozen=True)
class JpegInfo:
    width: int
    height: int
    scan_count: int


@dataclass(frozen=True)
class ImageCopy:
    width: int
    height: int
    content: bytes


# Место в очереди на обработку. Держать его нужно на всё время работы
# с файлом, от чтения до записи в хранилище: тогда ждущие своей очереди
# не занимают память своими файлами, а стандартный пул потоков — картинками.
# В пуле потоков на несколько больше, чем ядер, поэтому вход на сайт
# (хеш пароля считается в том же пуле) всегда находит свободный
@asynccontextmanager
async def image_processing_slot() -> AsyncGenerator[None]:
    try:
        async with asyncio.timeout(SLOT_WAIT_SECONDS):
            await _processing_slots.acquire()
    except TimeoutError:
        raise ImageProcessingBusy from None
    try:
        yield
    finally:
        _processing_slots.release()


# Размер, в который картинка впишется при наибольшей стороне max_side.
# Маленькая картинка не увеличивается
def fitted_size(width: int, height: int, max_side: int) -> tuple[int, int]:
    scale = min(1.0, max_side / max(width, height))
    return max(1, round(width * scale)), max(1, round(height * scale))


# Размеры и число проходов из заголовка, без распаковки: по ним видно
# «картинку-бомбу» — маленький файл, который займёт сотни мегабайт памяти
async def read_jpeg_info(content: bytes) -> JpegInfo:
    return await asyncio.to_thread(_read_jpeg_info, content)


# Копии JPEG в WebP, вписанные в квадраты со сторонами max_sides (от большей
# к меньшей). Рисуются заново: из исходного файла остаются только точки
# изображения — без координат съёмки (EXIF) и всего, что в нём спрятали.
# Работа для процессора, поэтому в отдельном потоке
async def make_webp_copies(content: bytes, max_sides: Sequence[int]) -> list[ImageCopy]:
    return await asyncio.to_thread(_make_webp_copies, content, max_sides)


# Маркер FF DA (начало прохода) внутри сжатых данных встретиться не может
def _read_jpeg_info(content: bytes) -> JpegInfo:
    with _open_jpeg(content) as image:
        width, height = image.size
    return JpegInfo(width=width, height=height, scan_count=content.count(b"\xff\xda"))


# Заголовок JPEG без излишеств. Библиотека разбирает его медленно, и файл,
# набитый сотнями тысяч пустых частей, занял бы её на несколько секунд.
# Поэтому сначала считаем части сами: у каждой — FF, вид и длина, содержимое
# пропускаем. FF подряд — допустимый заполнитель, но и он считается
def _check_header(content: bytes) -> None:
    position = 2
    for _ in range(_MAX_HEADER_PARTS):
        marker = content[position : position + 2]
        if marker == b"\xff\xda":
            # Заголовок кончился, дальше — само изображение
            return
        if marker == b"\xff\xff":
            position += 1
        elif marker[:1] == b"\xff":
            position += 2 + int.from_bytes(content[position + 2 : position + 4], "big")
        else:
            break
    raise ImageUnreadable


def _open_jpeg(content: bytes) -> Image.Image:
    _check_header(content)
    try:
        # Другие форматы Pillow даже не пробует: меньше кода, в котором
        # могут найти уязвимость
        return Image.open(io.BytesIO(content), formats=("JPEG",))
    except Exception as error:
        raise ImageUnreadable from error


def _make_webp_copies(content: bytes, max_sides: Sequence[int]) -> list[ImageCopy]:
    try:
        # Исходная картинка занимает больше всего памяти, поэтому живёт
        # только до первой копии: остальные делаются уже из неё
        picture = _shrunk(_decode(content, max_sides[0]), max_sides[0])
        return [_webp_copy(_shrunk(picture, max_side)) for max_side in max_sides]
    except ImageUnreadable:
        raise
    except Exception as error:
        # Полного списка ошибок у Pillow нет: повреждённый файл даёт
        # OSError, SyntaxError, ValueError, struct.error и другие
        raise ImageUnreadable from error


# Распаковать JPEG. Сразу уменьшенным, но не меньше target_side: быстрее
# и в разы меньше памяти
def _decode(content: bytes, target_side: int) -> Image.Image:
    image = _open_jpeg(content)
    image.draft("RGB", fitted_size(*image.size, target_side))
    # Телефон снимает боком и пишет в EXIF, как повернуть
    ImageOps.exif_transpose(image, in_place=True)
    return image if image.mode == "RGB" else image.convert("RGB")


def _shrunk(picture: Image.Image, max_side: int) -> Image.Image:
    size = fitted_size(*picture.size, max_side)
    return picture if size == picture.size else picture.resize(size, Image.Resampling.LANCZOS)


def _webp_copy(picture: Image.Image) -> ImageCopy:
    buffer = io.BytesIO()
    picture.save(buffer, "WEBP", quality=_WEBP_QUALITY)
    return ImageCopy(width=picture.width, height=picture.height, content=buffer.getvalue())


def verify_webp_copy(content: bytes, expected: tuple[int, int]) -> None:
    """Проверить при переносе статический WebP, подготовленный прежним загрузчиком."""
    if len(content) < 20 or content[:4] != b"RIFF" or content[8:12] != b"WEBP":
        raise ImageUnreadable
    if int.from_bytes(content[4:8], "little") + 8 != len(content):
        raise ImageUnreadable
    try:
        with Image.open(io.BytesIO(content), formats=["WEBP"]) as image:
            if image.size != expected or image.is_animated or any(
                name in image.info for name in ("exif", "xmp", "icc_profile")
            ):
                raise ImageUnreadable
            image.load()
    except Exception as error:
        raise ImageUnreadable from error
