import asyncio

from fastapi import APIRouter, Request
from fastapi.responses import Response

from app.core.dependencies import SessionDep
from app.core.identifiers import parse_uuid
from app.core.pdf_sign import render_sign_pdf
from app.core.qr_code import qr_png
from app.core.templating import render_form_page
from app.modules.auth.dependencies import SellerDep
from app.modules.catalog.dependencies import storefront_url
from app.modules.catalog.domain.errors import TradePointNotFound
from app.modules.seller_app.features.download_storefront_sign.service import (
    load_storefront_sign,
)

router = APIRouter(include_in_schema=False)


@router.get("/account/points/{trade_point_id}/qr.pdf")
async def download_storefront_sign(
    request: Request, session: SessionDep, seller: SellerDep, trade_point_id: str
) -> Response:
    """Запросить данные своей точки или вернуть 404. Использовать storefront_url.

    Собрать QR и PDF через адаптеры вне цикла событий после освобождения БД.
    Вернуть application/pdf как вложение с no-store. Не сохранять файл.
    """
    try:
        sign = await load_storefront_sign(session, seller.id, parse_uuid(trade_point_id))
    except TradePointNotFound as error:
        return render_form_page(
            request, "seller_app/templates/not_found.html", {"current_user": seller}, [error]
        )
    url = storefront_url(sign.slug)

    def render() -> bytes:
        return render_sign_pdf(
            title=sign.name,
            image_png=qr_png(url),
            caption=url,
            brand="Donseller",
            instruction="Наведите камеру, чтобы увидеть товары и цены",
        )

    return Response(
        await asyncio.to_thread(render),
        media_type="application/pdf",
        headers={
            "Cache-Control": "private, no-store",
            "Content-Disposition": f'attachment; filename="{sign.slug}-qr.pdf"',
        },
    )
