from datetime import UTC, datetime

from celery import shared_task

from app.core.mailer import send_email
from app.core.settings import settings
from app.core.templating import render_text
from app.modules.auth.domain.email_confirmation import create_email_confirmation_token
from app.modules.auth.domain.user import UserStatus
from app.modules.auth.subscribers.loading import load_user

EMAIL_SUBJECT = "Подтвердите email на Donseller"
EMAIL_TEMPLATE = "auth/emails/email_confirmation.txt"


# Письмо со ссылкой подтверждения email: после регистрации и по кнопке
# «Отправить ещё раз». Подтверждённому и заблокированному не шлём —
# так повторная доставка события не даёт лишних писем.
# Сбой почты (OSError, в том числе smtplib.SMTPException) — повтор с растущей паузой
@shared_task(
    name="auth.send_email_confirmation",
    autoretry_for=(OSError,),
    retry_backoff=True,
    retry_backoff_max=600,
    max_retries=8,
)
def send_email_confirmation(user_id: str) -> None:
    user = load_user(user_id)
    if user is None or user.is_email_verified or user.status != UserStatus.ACTIVE:
        return

    token = create_email_confirmation_token(user.id, user.email, datetime.now(UTC))
    text = render_text(
        EMAIL_TEMPLATE,
        link=f"{settings.FRONTEND_URL}/confirm-email?token={token}",
        hours=settings.EMAIL_TOKEN_TTL_MINUTES // 60,
    )
    send_email(user.email, EMAIL_SUBJECT, text)
