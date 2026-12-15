import uuid
from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, Response

from app.core.client_ip import client_ip
from app.core.csrf import is_csrf_valid
from app.core.dependencies import SessionDep
from app.core.form_values import form_text
from app.core.rate_limit import InMemoryRateLimiter
from app.core.signed_tokens import read_token, sign_token
from app.core.templating import templates
from app.modules.auth.dependencies import CurrentUserOrNoneDep
from app.modules.catalog.domain.errors import CustomerPhoneUnavailable
from app.modules.catalog.domain.phone_reveal_action import PhoneRevealAction
from app.modules.site.features.reveal_phone.service import reveal_phone

PHONE_REVEALS_PER_IP = InMemoryRateLimiter(max_attempts=30, window_seconds=60)
PHONE_ACTION_LIFETIME = timedelta(minutes=30)
PHONE_ACTION_PURPOSE = "reveal_phone"

router = APIRouter(include_in_schema=False)


def issue_phone_action(
    trade_point_id: uuid.UUID, phone_revision: uuid.UUID, product_id: uuid.UUID | None, now: datetime
) -> str:
    """Выдать форме короткоживущий подписанный ключ без номера и данных посетителя.

    Привязать случайный идентификатор, цель, версию и срок к одному действию.
    В предпросмотре ключей нет. GET не пишет в БД.
    """
    return sign_token(
        PHONE_ACTION_PURPOSE,
        {
            "jti": str(uuid.uuid4()),
            "point": str(trade_point_id),
            "revision": str(phone_revision),
            "product": str(product_id) if product_id else None,
        },
        now + PHONE_ACTION_LIFETIME,
    )


def verify_phone_action(token: str, now: datetime) -> PhoneRevealAction:
    """Проверить назначение, целостность и срок либо поднять CustomerPhoneUnavailable."""
    try:
        data, expires_at = read_token(
            token, PHONE_ACTION_PURPOSE, required=("jti", "point", "revision"), now=now
        )
        return PhoneRevealAction(
            uuid.UUID(data["jti"]),
            uuid.UUID(data["point"]),
            uuid.UUID(data["revision"]),
            uuid.UUID(data["product"]) if data["product"] is not None else None,
            expires_at,
        )
    except (ValueError, KeyError, TypeError, AttributeError):
        raise CustomerPhoneUnavailable() from None


@router.post("/{slug}/phone", response_class=HTMLResponse)
async def reveal_phone_form(
    request: Request, session: SessionDep, current_user: CurrentUserOrNoneDep, slug: str
) -> Response:
    """Общий POST двух форм. Проверить CSRF, лимит по IP и подписанное действие.

    Использовать доверенную схему client_ip. При лимите 429 и Retry-After.
    Передавать id вошедшего из зависимости. Ответ с tel: доступен без JS,
    без параметров в URL, с private, no-store. Ошибки не раскрывают номер.
    """
    headers = {"Cache-Control": "private, no-store", "X-Robots-Tag": "noindex"}
    context = {"current_user": current_user}
    form = await request.form()
    status = 200
    if not is_csrf_valid(request, form_text(form, "csrf_token")):
        status = 403
    elif retry := PHONE_REVEALS_PER_IP.hit(client_ip(request)):
        status = 429
        headers["Retry-After"] = str(retry)
    else:
        now = datetime.now(UTC)
        try:
            action = verify_phone_action(form_text(form, "action"), now)
            result = await reveal_phone(
                session, slug, action, current_user.id if current_user else None, now
            )
            context.update(phone=result.phone, slug=slug.lower())
        except CustomerPhoneUnavailable:
            status = 404
    return templates.TemplateResponse(
        request,
        "site/features/reveal_phone/phone.html",
        {**context, "status": status},
        status_code=status,
        headers=headers,
    )
