from typing import Any, Protocol

# Значения HTML-формы для входов pages.py. Классы Starlette не нужны:
# подходит всё, у чего есть get и getlist (FormData). Поэтому файл можно
# импортировать и там, где веба быть не должно


class FormValues(Protocol):
    def get(self, key: str, default: Any = None) -> Any: ...

    def getlist(self, key: str) -> list[Any]: ...


# Значение поля строкой. Файл вместо текста (подделанная форма) — пустое поле
def form_text(form: FormValues, name: str) -> str:
    value = form.get(name)
    return value if isinstance(value, str) else ""


# Все значения поля с несколькими галочками, только строки
def form_texts(form: FormValues, name: str) -> tuple[str, ...]:
    return tuple(value for value in form.getlist(name) if isinstance(value, str))
