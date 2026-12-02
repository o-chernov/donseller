from celery import shared_task

from app.core.mailer import send_email
from app.core.settings import settings
from app.core.task_retries import RETRY_ON_ANY_ERROR
from app.core.templating import render_text
from app.modules.auth.subscribers.loading import load_user

EMAIL_SUBJECT = "Пароль на Donseller изменён"
EMAIL_TEMPLATE = "auth/emails/password_changed.txt"


# Уведомление о смене пароля: если пароль менял не владелец, он узнает об этом
# сразу и восстановит доступ
@shared_task(name="auth.send_password_changed_notice", **RETRY_ON_ANY_ERROR)
def send_password_changed_notice(user_id: str) -> None:
    user = load_user(user_id)
    if user is None:
        return
    text = render_text(EMAIL_TEMPLATE, reset_link=f"{settings.FRONTEND_URL}/password-reset")
    send_email(user.email, EMAIL_SUBJECT, text)
