from enum import StrEnum


# События модуля auth (имя — <модуль>.<факт в прошедшем времени>).
# На каждое реагирует подписчик, который отправляет письмо
class AuthEvent(StrEnum):
    USER_REGISTERED = "auth.user_registered"
    EMAIL_CONFIRMATION_REQUESTED = "auth.email_confirmation_requested"
    PASSWORD_RESET_REQUESTED = "auth.password_reset_requested"
    PASSWORD_CHANGE_REQUESTED = "auth.password_change_requested"
    PASSWORD_CHANGED = "auth.password_changed"
