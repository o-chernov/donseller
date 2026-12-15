"""Локальная генерация QR для печати."""

from io import BytesIO


def qr_png(text: str) -> bytes:
    """Закодировать переданную строку в PNG для печати с полями вокруг кода.

    Синхронный вызов в рабочем потоке. Не обращаться к сети и хранилищу.
    """
    import segno

    image = BytesIO()
    segno.make_qr(text, error="m").save(image, kind="png", scale=12, border=4)
    return image.getvalue()
