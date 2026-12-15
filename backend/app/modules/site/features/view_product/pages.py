from datetime import UTC, datetime

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, Response

from app.core.dependencies import SessionDep
from app.core.identifiers import parse_uuid
from app.core.templating import templates
from app.modules.auth.dependencies import CurrentUserOrNoneDep
from app.modules.catalog.dependencies import storefront_url
from app.modules.catalog.domain.errors import ProductNotFound, TradePointNotFound
from app.modules.site.features.reveal_phone.pages import issue_phone_action
from app.modules.site.features.view_product.service import load_product_page
from app.modules.site.features.view_storefront.pages import (
    not_found,
    read_filters,
    sharing_image_url,
    storefront_list_path,
)

router = APIRouter(include_in_schema=False)


@router.get("/{slug}/products/{product_id}", response_class=HTMLResponse)
async def product_page(
    request: Request,
    session: SessionDep,
    current_user: CurrentUserOrNoneDep,
    slug: str,
    product_id: str,
) -> Response:
    """Разобрать id через parse_uuid, запросить карточку либо отдать общую 404.

    Для возврата использовать storefront_list_path и проверенные фильтры, для
    передачи и метаданных — чистый storefront_url. Форма раскрытия привязана
    к данному товару. Приватная шапка требует private, no-store.
    """
    now = datetime.now(UTC)
    try:
        page = await load_product_page(session, slug, parse_uuid(product_id), now)
    except (TradePointNotFound, ProductNotFound):
        return not_found(request, current_user)
    point = page.point
    return templates.TemplateResponse(
        request,
        "site/features/view_product/product.html",
        {
            "page": page,
            "current_user": current_user,
            "canonical_url": storefront_url(point.slug, product_id=page.product.id),
            "sharing_image": sharing_image_url(page.product.main_photo),
            "back": storefront_list_path(
                point.slug, read_filters(request), anchor_product_id=page.product.id
            ),
            "phone_action": issue_phone_action(point.id, point.phone_revision, page.product.id, now)
            if point.phone_revision
            else None,
        },
        headers={"Cache-Control": "private, no-store"},
    )
