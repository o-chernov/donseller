import asyncio
import uuid
from datetime import UTC, datetime

from celery import shared_task

from app.core.database import worker_session
from app.core.email_templating import render_html, render_text
from app.core.mailer import send_email
from app.core.settings import settings
from app.core.task_retries import RETRY_ON_ANY_ERROR
from app.modules.auth.domain.password_reset_token import create_password_reset_token
from app.modules.auth.domain.user import User

EMAIL_SUBJECT = "Сброс пароля на Donseller"
EMAIL_TEXT_TEMPLATE = "auth/emails/password_reset.txt"
EMAIL_HTML_TEMPLATE = "auth/emails/password_reset.html"


# Письмо со ссылкой сброса пароля. Повтор после сбоя создаст новый ключ,
# а ключ из неотправленного письма просто истечёт
@shared_task(name="auth.send_password_reset_link", **RETRY_ON_ANY_ERROR)
def send_password_reset_link(user_id: str) -> None:
    letter = asyncio.run(_create_reset_link(uuid.UUID(user_id)))
    if letter is None:
        return
    email, link = letter
    send_email(
        email,
        EMAIL_SUBJECT,
        render_text(EMAIL_TEXT_TEMPLATE, link=link),
        render_html(EMAIL_HTML_TEMPLATE, subject=EMAIL_SUBJECT, link=link),
    )


# Ключ для ссылки создаёт подписчик: в событии секретов нет. Каждая попытка
# отправки — новый ключ; ключ из письма, которое не дошло, просто истечёт.
# Заблокированному письмо тоже уходит: иначе, забыв пароль, он не сможет
# войти и узнать причину блокировки
async def _create_reset_link(user_id: uuid.UUID) -> tuple[str, str] | None:
    async with worker_session() as session:
        user = await session.get(User, user_id)
        if user is None:
            return None
        token = create_password_reset_token(session, user.id, datetime.now(UTC))
        await session.commit()
        return user.email, f"{settings.FRONTEND_URL}/password-reset/new?token={token}"
