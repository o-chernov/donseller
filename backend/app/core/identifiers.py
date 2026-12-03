import uuid


# Идентификатор из адреса страницы или поля формы. Строка, которая не UUID, —
# None: вызывающий отвечает «не найдено» или ошибкой поля. Если отдать разбор
# FastAPI, кривой id дал бы JSON 422 с введённым значением, а не страницу
def parse_uuid(value: str | None) -> uuid.UUID | None:
    if not value:
        return None
    try:
        return uuid.UUID(value)
    except ValueError:
        return None
