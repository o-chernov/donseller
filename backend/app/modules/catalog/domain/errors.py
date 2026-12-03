from app.core.errors import AppError

# Ошибки каталога: торговые точки и товары. Код уходит в шаблон, тот
# подставляет текст. field — поле формы, под которым показать ошибку


# Точки нет или она чужая — ответ один и тот же: по нему нельзя понять,
# существует ли чужая точка
class TradePointNotFound(AppError):
    code = "CATALOG_TRADE_POINT_NOT_FOUND"
    status_code = 404


class ProductNotFound(AppError):
    code = "CATALOG_PRODUCT_NOT_FOUND"
    status_code = 404


# Параметр max_trade_points — сколько точек даёт тариф
class TradePointLimitReached(AppError):
    code = "CATALOG_TRADE_POINT_LIMIT_REACHED"
    status_code = 403


# Товары добавляются только к одобренной точке
class TradePointNotApproved(AppError):
    code = "CATALOG_TRADE_POINT_NOT_APPROVED"
    status_code = 409


# Поля точки. Параметры min_length и max_length — допустимая длина


class TradePointNameInvalid(AppError):
    code = "CATALOG_TRADE_POINT_NAME_INVALID"
    status_code = 400
    field = "name"


class TradePointKindRequired(AppError):
    code = "CATALOG_TRADE_POINT_KIND_REQUIRED"
    status_code = 400
    field = "kind"


class CityRequired(AppError):
    code = "CATALOG_CITY_REQUIRED"
    status_code = 400
    field = "city_id"


class AddressRequired(AppError):
    code = "CATALOG_ADDRESS_REQUIRED"
    status_code = 400
    field = "address"


class AddressTooLong(AppError):
    code = "CATALOG_ADDRESS_TOO_LONG"
    status_code = 400
    field = "address"


class LocationDetailsTooLong(AppError):
    code = "CATALOG_LOCATION_DETAILS_TOO_LONG"
    status_code = 400
    field = "location_details"


# Параметр day — день недели (mon … sun), в котором ошибка
class OpeningHoursInvalid(AppError):
    code = "CATALOG_OPENING_HOURS_INVALID"
    status_code = 400
    field = "opening_hours"


# Нет ни одного рабочего дня и нет примечания («по договорённости»)
class OpeningHoursEmpty(AppError):
    code = "CATALOG_OPENING_HOURS_EMPTY"
    status_code = 400
    field = "opening_hours"


class OpeningHoursNoteTooLong(AppError):
    code = "CATALOG_OPENING_HOURS_NOTE_TOO_LONG"
    status_code = 400
    field = "opening_hours_note"


class PaymentMethodInvalid(AppError):
    code = "CATALOG_PAYMENT_METHOD_INVALID"
    status_code = 400
    field = "payment_methods"


class TradePointDescriptionTooLong(AppError):
    code = "CATALOG_TRADE_POINT_DESCRIPTION_TOO_LONG"
    status_code = 400
    field = "description"


# Поля товара


class ProductNameInvalid(AppError):
    code = "CATALOG_PRODUCT_NAME_INVALID"
    status_code = 400
    field = "name"


class CategoryRequired(AppError):
    code = "CATALOG_CATEGORY_REQUIRED"
    status_code = 400
    field = "category_id"


# Параметры min_price и max_price — допустимые границы цены
class PriceInvalid(AppError):
    code = "CATALOG_PRICE_INVALID"
    status_code = 400
    field = "price"


class PriceUnitRequired(AppError):
    code = "CATALOG_PRICE_UNIT_REQUIRED"
    status_code = 400
    field = "price_unit"


class AvailabilityRequired(AppError):
    code = "CATALOG_AVAILABILITY_REQUIRED"
    status_code = 400
    field = "availability"


class VisibilityInvalid(AppError):
    code = "CATALOG_VISIBILITY_INVALID"
    status_code = 400


class BrandTooLong(AppError):
    code = "CATALOG_BRAND_TOO_LONG"
    status_code = 400
    field = "brand"


class OriginTooLong(AppError):
    code = "CATALOG_ORIGIN_TOO_LONG"
    status_code = 400
    field = "origin"


class ProductDescriptionTooLong(AppError):
    code = "CATALOG_PRODUCT_DESCRIPTION_TOO_LONG"
    status_code = 400
    field = "description"
