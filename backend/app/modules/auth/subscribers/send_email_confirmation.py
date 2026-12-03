from datetime import UTC, datetime

from celery import shared_task

from app.core.email_templating import render_html, render_text
from app.core.mailer import send_email
from app.core.settings import settings
from app.core.task_retries import RETRY_ON_ANY_ERROR
from app.modules.auth.domain.email_confirmation import create_email_confirmation_token
from app.modules.auth.domain.user import is_user_blocked
from app.modules.auth.subscribers.loading import load_user

EMAIL_SUBJECT = "Подтвердите email на Donseller"
EMAIL_TEXT_TEMPLATE = "auth/emails/email_confirmation.txt"
EMAIL_HTML_TEMPLATE = "auth/emails/email_confirmation.html"


# Письмо со ссылкой подтверждения email: после регистрации и по кнопке
# «Отправить ещё раз». Подтверждённому и заблокированному не шлём —
# так повторная доставка события не даёт лишних писем. Отправка — последний
# шаг, поэтому повтор задачи после сбоя не даст двух писем
@shared_task(name="auth.send_email_confirmation", **RETRY_ON_ANY_ERROR)
def send_email_confirmation(user_id: str) -> None:
    user = load_user(user_id)
    if user is None or user.is_email_verified or is_user_blocked(user):
        return

    token = create_email_confirmation_token(user.id, user.email, datetime.now(UTC))
    letter = {
        "subject": EMAIL_SUBJECT,
        "link": f"{settings.FRONTEND_URL}/confirm-email?token={token}",
        "link_lifetime": link_lifetime_text(settings.EMAIL_TOKEN_TTL_MINUTES),
    }
    send_email(
        user.email,
        EMAIL_SUBJECT,
        render_text(EMAIL_TEXT_TEMPLATE, **letter),
        render_html(EMAIL_HTML_TEMPLATE, **letter),
    )


# Срок ссылки для письма: целые часы — «6 ч.», иначе минуты — «90 мин.»
def link_lifetime_text(minutes: int) -> str:
    if minutes % 60 == 0:
        return f"{minutes // 60} ч."
    return f"{minutes} мин."
