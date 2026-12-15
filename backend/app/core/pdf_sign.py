"""Печать одной таблички A5. Сторонний формат остаётся внутри адаптера."""

from io import BytesIO
from pathlib import Path
from threading import Lock

# ReportLab переиспользует регистрацию шрифта в процессе.
_RENDER_LOCK = Lock()
_FONT = "DejaVuSans"


def render_sign_pdf(
    *, title: str, image_png: bytes, caption: str, brand: str, instruction: str
) -> bytes:
    """Синхронно собрать документ в памяти. Вызов только в рабочем потоке."""
    from reportlab.lib.pagesizes import A5
    from reportlab.lib.utils import ImageReader
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    from reportlab.pdfgen.canvas import Canvas

    with _RENDER_LOCK:
        if _FONT not in pdfmetrics.getRegisteredFontNames():
            pdfmetrics.registerFont(
                TTFont(_FONT, str(Path(__file__).parent / "fonts" / "DejaVuSans.ttf"))
            )
        buffer = BytesIO()
        page = Canvas(buffer, pagesize=A5)
        page.setTitle(title)
        width, height = A5

        def centered(text: str, middle: float, size: int, max_lines: int) -> None:
            # Длинное название без пробелов также помещается в область печати.
            while True:
                lines = []
                rest = text
                while rest:
                    end = 0
                    for end in range(1, len(rest) + 1):
                        if pdfmetrics.stringWidth(rest[:end], _FONT, size) > width - 58:
                            end = max(1, end - 1)
                            end = max(rest.rfind(" ", 0, end + 1), 0) or end
                            break
                    lines.append(rest[:end])
                    rest = rest[end:].lstrip()
                if len(lines) <= max_lines or size <= 8:
                    break
                size -= 1
            page.setFont(_FONT, size)
            for i, line in enumerate(lines):
                page.drawCentredString(
                    width / 2, middle - size * (0.34 + 1.18 * (i - (len(lines) - 1) / 2)), line
                )

        page.setFillColorRGB(0.77, 0.28, 0)
        page.roundRect(width / 2 - 62, height - 63, 124, 36, 18, fill=1, stroke=0)
        page.setFillColorRGB(1, 1, 1)
        centered(brand, height - 45, 17, 1)
        page.setFillColorRGB(0.11, 0.10, 0.09)
        centered(title, height - 123, 30, 3)
        side = 265
        page.drawImage(ImageReader(BytesIO(image_png)), (width - side) / 2, 142, side, side)
        centered(instruction, 115, 16, 2)
        page.setFillColorRGB(0.62, 0.22, 0)
        centered(caption, 55, 14, 2)
        page.showPage()
        page.save()
        return buffer.getvalue()
