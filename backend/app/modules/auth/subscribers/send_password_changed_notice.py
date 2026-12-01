from celery import shared_task

from app.core.mailer import send_email
from app.core.settings import settings
from app.core.templating import render_text
from app.modules.auth.subscribers.loading import load_user

EMAIL_SUBJECT = "Пароль на Donseller изменён"
EMAIL_TEMPLATE = "auth/emails/password_changed.txt"


# Уведомление о смене пароля: если пароль менял не владелец, он узнает об этом
# сразу и восстановит доступ. Сбой почты — повтор с растущей паузой
@shared_task(
    name="auth.send_password_changed_notice",
    autoretry_for=(OSError,),
    retry_backoff=True,
    retry_backoff_max=600,
    max_retries=8,
)
def send_password_changed_notice(user_id: str) -> None:
    user = load_user(user_id)
    if user is None:
        return
    text = render_text(EMAIL_TEMPLATE, reset_link=f"{settings.FRONTEND_URL}/password-reset")
    send_email(user.email, EMAIL_SUBJECT, text)
