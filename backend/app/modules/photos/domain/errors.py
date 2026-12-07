from app.core.errors import AppError

# Ошибки загрузки фото. Разные коды — только там, где у человека разное
# действие: выбрать другой файл, повторить позже, вернуться завтра


# Файл больше предела или в нём слишком много точек. Параметры max_megabytes
# и max_megapixels — сколько можно
class PhotoFileTooLarge(AppError):
    code = "PHOTOS_FILE_TOO_LARGE"
    status_code = 413


# Не картинка, не тот формат или файл повреждён
class PhotoFileUnreadable(AppError):
    code = "PHOTOS_FILE_UNREADABLE"
    status_code = 400


# Фото маленькое или слишком вытянутое: товар на нём не разглядеть.
# Параметр min_side — сколько точек нужно по короткой стороне
class PhotoTooSmall(AppError):
    code = "PHOTOS_TOO_SMALL"
    status_code = 400


# Сервер занят или хранилище не отвечает. Действие одно — повторить
class PhotosTemporarilyUnavailable(AppError):
    code = "PHOTOS_TEMPORARILY_UNAVAILABLE"
    status_code = 503


# Слишком много загрузок за сутки. Параметр retry_after_seconds — через
# сколько секунд можно снова
class PhotoUploadLimitReached(AppError):
    code = "PHOTOS_UPLOAD_LIMIT_REACHED"
    status_code = 429
