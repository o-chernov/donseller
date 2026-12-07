import io
import os

from PIL import Image

# Пробные картинки для тестов. Pillow здесь — чтобы собрать входной файл
# и разобрать готовые копии; в самом приложении она видна только
# в core/images.py

# Номера полей EXIF: поворот, описание, координаты съёмки
EXIF_ORIENTATION = 0x0112
EXIF_DESCRIPTION = 0x010E
EXIF_GPS = 0x8825


# Картинка, похожая на фото: крупные цветные пятна, а не ровный фон
def picture(width: int = 1600, height: int = 1200) -> Image.Image:
    spots = Image.frombytes("RGB", (40, 30), os.urandom(40 * 30 * 3))
    return spots.resize((width, height), Image.Resampling.BICUBIC)


def jpeg(width: int = 1600, height: int = 1200, **options: object) -> bytes:
    buffer = io.BytesIO()
    picture(width, height).save(buffer, "JPEG", quality=85, **options)
    return buffer.getvalue()


def opened(content: bytes) -> Image.Image:
    return Image.open(io.BytesIO(content))
