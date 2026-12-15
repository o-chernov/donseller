from datetime import UTC, datetime

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, Response

from app.core.dependencies import SessionDep
from app.core.identifiers import parse_uuid
from app.core.templating import templates
from app.modules.auth.dependencies import SellerDep
from app.modules.catalog.domain.errors import TradePointNotFound
from app.modules.site.features.preview_storefront.service import load_storefront_preview
from app.modules.site.features.view_storefront import layout
from app.modules.site.features.view_storefront.pages import address_link, not_found

router = APIRouter(include_in_schema=False)


@router.get("/account/points/{trade_point_id}/preview", response_class=HTMLResponse)
async def preview_storefront_page(
    request: Request, session: SessionDep, seller: SellerDep, trade_point_id: str
) -> Response:
    """Владелец из SellerDep, id из parse_uuid. Чужая точка даёт 404.

    Передать в STOREFRONT_LAYOUT.compose только preview.data. Оболочка добавит
    пояснения без ссылок передачи, QR и раскрытия телефона. no-store и noindex.
    """
    try:
        preview = await load_storefront_preview(
            session, seller.id, parse_uuid(trade_point_id), datetime.now(UTC)
        )
    except TradePointNotFound:
        return not_found(request, seller)
    return templates.TemplateResponse(
        request,
        "site/features/preview_storefront/preview.html",
        {
            "current_user": seller,
            "preview": preview,
            "data": preview.data,
            "composition": layout.STOREFRONT_LAYOUT.compose(preview.data),
            "phone_action": None,
            "canonical_url": None,
            "map_url": address_link(preview.data.point.city_name, preview.data.point.address),
        },
        headers={"Cache-Control": "private, no-store", "X-Robots-Tag": "noindex"},
    )
