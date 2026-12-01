import asyncio
import uuid
from datetime import UTC, datetime

from celery import shared_task

from app.core.database import worker_session
from app.core.mailer import send_email
from app.core.settings import settings
from app.core.templating import render_text
from app.modules.auth.domain.password_reset_token import create_password_reset_token
from app.modules.auth.domain.user import User, UserStatus

EMAIL_SUBJECT = "Сброс пароля на Donseller"
EMAIL_TEMPLATE = "auth/emails/password_reset.txt"


# Письмо со ссылкой сброса пароля. Сбой почты — повтор с растущей паузой
@shared_task(
    name="auth.send_password_reset_link",
    autoretry_for=(OSError,),
    retry_backoff=True,
    retry_backoff_max=600,
    max_retries=8,
)
def send_password_reset_link(user_id: str) -> None:
    letter = asyncio.run(_create_reset_link(uuid.UUID(user_id)))
    if letter is None:
        return
    email, link = letter
    send_email(email, EMAIL_SUBJECT, render_text(EMAIL_TEMPLATE, link=link))


# Ключ для ссылки создаёт подписчик: в событии секретов нет. Каждая попытка
# отправки — новый ключ; ключ из письма, которое не дошло, просто истечёт
async def _create_reset_link(user_id: uuid.UUID) -> tuple[str, str] | None:
    async with worker_session() as session:
        user = await session.get(User, user_id)
        if user is None or user.status != UserStatus.ACTIVE:
            return None
        token = create_password_reset_token(session, user.id, datetime.now(UTC))
        await session.commit()
        return user.email, f"{settings.FRONTEND_URL}/password-reset/new?token={token}"
