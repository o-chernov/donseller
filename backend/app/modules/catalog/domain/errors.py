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


# Товары добавляются только к одобренной точке в подключённом городе
class TradePointNotApproved(AppError):
    code = "CATALOG_TRADE_POINT_NOT_APPROVED"
    status_code = 409


# Проверка. Решение — о версии, которую видел проверяющий: продавец с тех пор
# поправил текст или запись уже проверили — решение не применяется. Действие
# у проверяющего одно — посмотреть запись ещё раз, поэтому и код один
class ModerationItemChanged(AppError):
    code = "CATALOG_MODERATION_ITEM_CHANGED"
    status_code = 409


# Причина отказа не выбрана или не из списка для этого вида записи
class RejectionReasonRequired(AppError):
    code = "CATALOG_REJECTION_REASON_REQUIRED"
    status_code = 400


# Для «Другого» нужен комментарий: иначе продавец не поймёт, что исправить
class RejectionCommentRequired(AppError):
    code = "CATALOG_REJECTION_COMMENT_REQUIRED"
    status_code = 400


# Параметр max_length — сколько символов можно
class RejectionCommentTooLong(AppError):
    code = "CATALOG_REJECTION_COMMENT_TOO_LONG"
    status_code = 400


# Поля точки. Параметры min_length и max_length — допустимая длина
# (у описаний — тоже: оно обязательно и не короче min_length)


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


class TradePointDescriptionInvalid(AppError):
    code = "CATALOG_TRADE_POINT_DESCRIPTION_INVALID"
    status_code = 400
    field = "description"


# Ссылка на точку: не тот формат. Параметры min_length и max_length — длина
class TradePointSlugInvalid(AppError):
    code = "CATALOG_TRADE_POINT_SLUG_INVALID"
    status_code = 400
    field = "slug"


# Ссылка занята другой точкой или зарезервирована сайтом. Код один:
# действие у продавца одно — выбрать другую
class TradePointSlugTaken(AppError):
    code = "CATALOG_TRADE_POINT_SLUG_TAKEN"
    status_code = 400
    field = "slug"


# Направления точки: не выбраны, слишком много или не из справочника.
# Параметры min_count и max_count — сколько можно отметить
class TradePointCategoriesInvalid(AppError):
    code = "CATALOG_TRADE_POINT_CATEGORIES_INVALID"
    status_code = 400
    field = "category_ids"


class LegalStatusRequired(AppError):
    code = "CATALOG_LEGAL_STATUS_REQUIRED"
    status_code = 400
    field = "legal_status"


# ИНН не той длины или с неверными контрольными цифрами. Параметр length —
# сколько цифр нужно при выбранном статусе (None — статус не выбран)
class InnInvalid(AppError):
    code = "CATALOG_INN_INVALID"
    status_code = 400
    field = "inn"


# Состояние товаров: новые или б/у. Поле формы одно у точки и товара


class ConditionRequired(AppError):
    code = "CATALOG_CONDITION_REQUIRED"
    status_code = 400
    field = "condition"


# Состояние, которое Donseller сейчас не принимает (б/у)
class ConditionNotAccepted(AppError):
    code = "CATALOG_CONDITION_NOT_ACCEPTED"
    status_code = 400
    field = "condition"


# Фото товара и точки, аватарка точки


# Параметр min_count — сколько фото нужно
class PhotosRequired(AppError):
    code = "CATALOG_PHOTOS_REQUIRED"
    status_code = 400
    field = "photo_ids"


# Параметр max_count — сколько фото можно
class TooManyPhotos(AppError):
    code = "CATALOG_TOO_MANY_PHOTOS"
    status_code = 400
    field = "photo_ids"


# Фото стёрто уборкой, чужое или id не тот. Ответ один: по нему нельзя
# понять, существует ли чужое фото, а действие одно — загрузить заново
class PhotoUnavailable(AppError):
    code = "CATALOG_PHOTO_UNAVAILABLE"
    status_code = 400
    field = "photo_ids"


class AvatarUnavailable(AppError):
    code = "CATALOG_AVATAR_UNAVAILABLE"
    status_code = 400
    field = "avatar_photo_id"


class AvatarNotSquare(AppError):
    code = "CATALOG_AVATAR_NOT_SQUARE"
    status_code = 400
    field = "avatar_photo_id"


# Порог активной точки неверен у одного или нескольких направлений.
# Параметры min_threshold и max_threshold — допустимые границы,
# category_names — названия направлений через запятую
class ActivityThresholdInvalid(AppError):
    code = "CATALOG_ACTIVITY_THRESHOLD_INVALID"
    status_code = 400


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


class ProductDescriptionInvalid(AppError):
    code = "CATALOG_PRODUCT_DESCRIPTION_INVALID"
    status_code = 400
    field = "description"


class BannerTitleInvalid(AppError):
    code = "CATALOG_BANNER_TITLE_INVALID"
    status_code = 400
    field = "title"


class BannerPeriodInvalid(AppError):
    code = "CATALOG_BANNER_PERIOD_INVALID"
    status_code = 400
    field = "last_day"


class BannerTargetInvalid(AppError):
    code = "CATALOG_BANNER_TARGET_INVALID"
    status_code = 400
    field = "target"


class CustomerPhoneInvalid(AppError):
    code = "CATALOG_CUSTOMER_PHONE_INVALID"
    status_code = 400
    field = "phone"


class PhoneRejectionReasonRequired(AppError):
    code = "CATALOG_PHONE_REJECTION_REASON_REQUIRED"
    status_code = 400
    field = "reason"


# Старая форма, закрытая точка, пропавший товар и неподтверждённый контакт
# не должны выдавать покупателю причину недоступности или сам номер.
class CustomerPhoneUnavailable(AppError):
    code = "CATALOG_CUSTOMER_PHONE_UNAVAILABLE"
    status_code = 404
