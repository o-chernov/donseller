from app.core.errors import AppError

# Ошибки модуля auth. Код уходит в шаблон, тот подставляет текст.
# HTTP-статус — рядом с кодом, field — поле формы, к которому относится ошибка


class EmailInvalid(AppError):
    code = "AUTH_EMAIL_INVALID"
    status_code = 400
    field = "email"


class EmailTaken(AppError):
    code = "AUTH_EMAIL_TAKEN"
    status_code = 409
    field = "email"


class PasswordTooShort(AppError):
    code = "AUTH_PASSWORD_TOO_SHORT"
    status_code = 400
    field = "password"


class PasswordTooLong(AppError):
    code = "AUTH_PASSWORD_TOO_LONG"
    status_code = 400
    field = "password"


class PasswordTooCommon(AppError):
    code = "AUTH_PASSWORD_TOO_COMMON"
    status_code = 400
    field = "password"


class PasswordContainsEmail(AppError):
    code = "AUTH_PASSWORD_CONTAINS_EMAIL"
    status_code = 400
    field = "password"


class RoleRequired(AppError):
    code = "AUTH_ROLE_REQUIRED"
    status_code = 400
    field = "role"


class ConsentRequired(AppError):
    code = "AUTH_CONSENT_REQUIRED"
    status_code = 400
    field = "personal_data_consent"


# Один код на «нет такого email» и «неверный пароль»: по ответу нельзя
# понять, зарегистрирован ли email
class InvalidCredentials(AppError):
    code = "AUTH_INVALID_CREDENTIALS"
    status_code = 400


# Параметр retry_after_seconds — через сколько секунд можно снова
class TooManyAttempts(AppError):
    code = "AUTH_TOO_MANY_ATTEMPTS"
    status_code = 429


class ConfirmationLinkInvalid(AppError):
    code = "AUTH_CONFIRMATION_LINK_INVALID"
    status_code = 400


class PasswordResetLinkInvalid(AppError):
    code = "AUTH_PASSWORD_RESET_LINK_INVALID"
    status_code = 400


# Смена пароля в кабинете: текущий пароль введён неверно
class CurrentPasswordInvalid(AppError):
    code = "AUTH_CURRENT_PASSWORD_INVALID"
    status_code = 400
    field = "current_password"


# Неверный код из письма. Параметр attempts_left — сколько попыток осталось
class PasswordChangeCodeInvalid(AppError):
    code = "AUTH_PASSWORD_CHANGE_CODE_INVALID"
    status_code = 400
    field = "code"


# Код больше не действует: истёк, сгорел после ошибок или смену не начинали
class PasswordChangeExpired(AppError):
    code = "AUTH_PASSWORD_CHANGE_EXPIRED"
    status_code = 400


# Доступ. Страница вместо текста ведёт туда, где можно продолжить
# (ACCESS_REDIRECTS в main.py), API отвечает кодом


class LoginRequired(AppError):
    code = "AUTH_LOGIN_REQUIRED"
    status_code = 401


# Аккаунт заблокирован: открыты только выход и страница с причиной
class ActiveAccountRequired(AppError):
    code = "AUTH_ACCOUNT_BLOCKED"
    status_code = 403


# Раздел не для этой роли
class RoleNotAllowed(AppError):
    code = "AUTH_ROLE_NOT_ALLOWED"
    status_code = 403
