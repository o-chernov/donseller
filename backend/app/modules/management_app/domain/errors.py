from app.core.errors import AppError

# Ошибки модуля управления. Код уходит в шаблон, тот подставляет текст.
# Поля у ошибок нет: форма блокировки — во всплывающем окне, после ошибки
# страница открывается заново, и ошибку показываем над списком


class UserNotFound(AppError):
    code = "MANAGEMENT_USER_NOT_FOUND"
    status_code = 404


class UserCannotBeBlocked(AppError):
    code = "MANAGEMENT_USER_CANNOT_BE_BLOCKED"
    status_code = 400


class BlockReasonRequired(AppError):
    code = "MANAGEMENT_BLOCK_REASON_REQUIRED"
    status_code = 400


class BlockCommentRequired(AppError):
    code = "MANAGEMENT_BLOCK_COMMENT_REQUIRED"
    status_code = 400


# Параметр max_length — сколько символов можно
class BlockCommentTooLong(AppError):
    code = "MANAGEMENT_BLOCK_COMMENT_TOO_LONG"
    status_code = 400
