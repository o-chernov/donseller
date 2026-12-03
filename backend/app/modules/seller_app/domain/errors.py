from app.core.errors import AppError

# Ошибки сценариев продавца. Код уходит в шаблон, тот подставляет текст


# Точку открывают только с подтверждённым email: меньше точек от ботов
# и случайных регистраций, а будущая проверка ИИ платная
class EmailNotConfirmed(AppError):
    code = "SELLER_EMAIL_NOT_CONFIRMED"
    status_code = 403
