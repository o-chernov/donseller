from app.core.errors import AppError

# Ошибки акций для продавцов. Код уходит в шаблон, тот подставляет текст.
# field — поле формы, под которым показать ошибку


class CampaignNotFound(AppError):
    code = "SELLER_CAMPAIGNS_CAMPAIGN_NOT_FOUND"
    status_code = 404


# Акции нет в этом городе или id из адреса кривой
class CampaignRunNotFound(AppError):
    code = "SELLER_CAMPAIGNS_RUN_NOT_FOUND"
    status_code = 404


# Поля акции. Параметры min_length и max_length — допустимая длина


class CampaignTitleInvalid(AppError):
    code = "SELLER_CAMPAIGNS_TITLE_INVALID"
    status_code = 400
    field = "title"


class BadgeHintInvalid(AppError):
    code = "SELLER_CAMPAIGNS_BADGE_HINT_INVALID"
    status_code = 400
    field = "badge_hint"


# Параметры max_length и max_lines — сколько символов и строк можно
class ExtraBenefitsInvalid(AppError):
    code = "SELLER_CAMPAIGNS_EXTRA_BENEFITS_INVALID"
    status_code = 400
    field = "extra_benefits"


class AwardStrategyRequired(AppError):
    code = "SELLER_CAMPAIGNS_AWARD_STRATEGY_REQUIRED"
    status_code = 400
    field = "award_strategy"


# Параметры min_months и max_months — допустимый срок
class ProMonthsInvalid(AppError):
    code = "SELLER_CAMPAIGNS_PRO_MONTHS_INVALID"
    status_code = 400
    field = "pro_months"


# Места в городе


# Акцию не выбрали при подключении к городу
class CampaignRequired(AppError):
    code = "SELLER_CAMPAIGNS_CAMPAIGN_REQUIRED"
    status_code = 400


# Эта акция уже есть в городе — завершённая или нет
class CampaignAlreadyInCity(AppError):
    code = "SELLER_CAMPAIGNS_ALREADY_IN_CITY"
    status_code = 409


# Число мест в строке не число или больше max_count
class PlacesCountInvalid(AppError):
    code = "SELLER_CAMPAIGNS_PLACES_COUNT_INVALID"
    status_code = 400


class PlacesRequired(AppError):
    code = "SELLER_CAMPAIGNS_PLACES_REQUIRED"
    status_code = 400


# Мест меньше, чем уже занято. Параметры category_name (None — «любое
# направление») и taken — сколько занято
class PlacesBelowTaken(AppError):
    code = "SELLER_CAMPAIGNS_PLACES_BELOW_TAKEN"
    status_code = 400


# Начать раздачу можно только в подключённом городе
class CityNotConnected(AppError):
    code = "SELLER_CAMPAIGNS_CITY_NOT_CONNECTED"
    status_code = 409


# Действие не подходит состоянию акции в городе: она уже завершена,
# ещё не начата или уже начата. Действие у админа одно — посмотреть
# страницу ещё раз, поэтому и код один
class CampaignRunStateChanged(AppError):
    code = "SELLER_CAMPAIGNS_RUN_STATE_CHANGED"
    status_code = 409


# Пояснения администрации. Параметр max_length — сколько символов можно


class PauseNoteTooLong(AppError):
    code = "SELLER_CAMPAIGNS_PAUSE_NOTE_TOO_LONG"
    status_code = 400


class CancellationNoteTooLong(AppError):
    code = "SELLER_CAMPAIGNS_CANCELLATION_NOTE_TOO_LONG"
    status_code = 400


# Удаление: название акции введено не так, как оно написано
class DeletionNotConfirmed(AppError):
    code = "SELLER_CAMPAIGNS_DELETION_NOT_CONFIRMED"
    status_code = 400
