from celery import shared_task

from app.core.email_templating import render_html, render_text
from app.core.mailer import send_email
from app.core.settings import settings
from app.core.task_retries import RETRY_ON_ANY_ERROR
from app.modules.auth.subscribers.loading import load_user

EMAIL_SUBJECT = "Пароль на Donseller изменён"
EMAIL_TEXT_TEMPLATE = "auth/emails/password_changed.txt"
EMAIL_HTML_TEMPLATE = "auth/emails/password_changed.html"


# Уведомление о смене пароля: если пароль менял не владелец, он узнает об этом
# сразу и восстановит доступ
@shared_task(name="auth.send_password_changed_notice", **RETRY_ON_ANY_ERROR)
def send_password_changed_notice(user_id: str) -> None:
    user = load_user(user_id)
    if user is None:
        return
    reset_link = f"{settings.FRONTEND_URL}/password-reset"
    send_email(
        user.email,
        EMAIL_SUBJECT,
        render_text(EMAIL_TEXT_TEMPLATE, reset_link=reset_link),
        render_html(EMAIL_HTML_TEMPLATE, subject=EMAIL_SUBJECT, reset_link=reset_link),
    )
