from app.core.errors import AppError

# Ошибки модуля городов. Код уходит в шаблон, тот подставляет текст.
# field — поле формы, под которым показать ошибку


class CityNotFound(AppError):
    code = "CITIES_CITY_NOT_FOUND"
    status_code = 404


# Этапа нет в списке: форму подделали или страница устарела
class CityStageInvalid(AppError):
    code = "CITIES_STAGE_INVALID"
    status_code = 400


class OpeningDateInvalid(AppError):
    code = "CITIES_OPENING_DATE_INVALID"
    status_code = 400
    field = "opening_date"


class VkUrlInvalid(AppError):
    code = "CITIES_VK_URL_INVALID"
    status_code = 400
    field = "vk_url"


class MaxUrlInvalid(AppError):
    code = "CITIES_MAX_URL_INVALID"
    status_code = 400
    field = "max_url"
