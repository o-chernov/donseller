from typing import Any, ClassVar


# Ошибка приложения: код для клиента, HTTP-статус и параметры для текста.
# Текст пользователю бэкенд не отдаёт — по коду его подставляет шаблон.
# field — поле формы, к которому относится ошибка (None — ко всей форме)
class AppError(Exception):
    code: ClassVar[str]
    status_code: ClassVar[int]
    # У повторяемых групп формы имя поля зависит от конкретной строки.
    field: str | None = None

    def __init__(self, **params: Any) -> None:
        super().__init__(self.code)
        self.params = params


# Несколько ошибок в полях формы сразу: человек видит все и правит за один раз
class ValidationFailed(AppError):
    code = "VALIDATION_FAILED"
    status_code = 400

    def __init__(self, errors: list[AppError]) -> None:
        super().__init__()
        self.errors = errors
