import asyncio
import uuid
from datetime import UTC, datetime

from celery import shared_task

from app.core.database import worker_session
from app.core.email_templating import render_html, render_text
from app.core.mailer import send_email
from app.core.settings import settings
from app.core.task_retries import RETRY_ON_ANY_ERROR
from app.modules.auth.domain.password_change_request import (
    PASSWORD_CHANGE_CODE_LIFETIME,
    PasswordChangeRequest,
    hash_confirmation_code,
    new_confirmation_code,
)
from app.modules.auth.domain.user import User, is_user_blocked

EMAIL_SUBJECT = "Код для смены пароля на Donseller"
EMAIL_TEXT_TEMPLATE = "auth/emails/password_change_code.txt"
EMAIL_HTML_TEMPLATE = "auth/emails/password_change_code.html"


# Письмо с кодом для смены пароля. Отправка — последний шаг: повтор задачи
# после сбоя создаст новый код, а код из неотправленного письма просто
# не сработает
@shared_task(name="auth.send_password_change_code", **RETRY_ON_ANY_ERROR)
def send_password_change_code(request_id: str) -> None:
    letter = asyncio.run(_create_code(uuid.UUID(request_id)))
    if letter is None:
        return
    email, code = letter
    context = {
        "subject": EMAIL_SUBJECT,
        "code": code,
        "code_lifetime_minutes": int(PASSWORD_CHANGE_CODE_LIFETIME.total_seconds() // 60),
        "reset_link": f"{settings.FRONTEND_URL}/password-reset",
    }
    send_email(
        email,
        EMAIL_SUBJECT,
        render_text(EMAIL_TEXT_TEMPLATE, **context),
        render_html(EMAIL_HTML_TEMPLATE, **context),
    )


# Код придумывает подписчик: в событии секретов нет. В базу — только хеш.
# Погашенному, истёкшему запросу и заблокированному код не нужен
async def _create_code(request_id: uuid.UUID) -> tuple[str, str] | None:
    async with worker_session() as session:
        change_request = await session.get(PasswordChangeRequest, request_id)
        if (
            change_request is None
            or change_request.used_at is not None
            or change_request.expires_at <= datetime.now(UTC)
        ):
            return None
        user = await session.get(User, change_request.user_id)
        if user is None or is_user_blocked(user):
            return None

        code = new_confirmation_code()
        change_request.code_hash = hash_confirmation_code(change_request.id, code)
        await session.commit()
        return user.email, code
