from datetime import UTC, datetime
from typing import Annotated

from fastapi import Depends, Request

from app.core.database import SessionDep
from app.modules.auth.domain.user import User
from app.modules.auth.features.current_user.service import find_signed_in_user
from app.modules.auth.session_cookie import (
    queue_session_cookie,
    queue_session_cookie_deletion,
    read_session_token,
)

# Зависимости FastAPI, которые модуль auth даёт другим модулям


# Текущий пользователь по cookie сессии или None для гостя. Гость без cookie
# не стоит ни одного запроса к базе. Недействительную cookie убираем,
# продлённой сессии обновляем срок cookie
async def get_current_user(request: Request, session: SessionDep) -> User | None:
    token = read_session_token(request)
    if token is None:
        return None

    signed_in = await find_signed_in_user(session, token, datetime.now(UTC))
    if signed_in is None:
        queue_session_cookie_deletion(request)
        return None
    if signed_in.session_extended:
        queue_session_cookie(request, token)
    return signed_in.user


CurrentUserOrNoneDep = Annotated[User | None, Depends(get_current_user)]


# Страница только для вошедших. Точка сборки (main.py) отвечает на это
# исключение редиректом на страницу входа
class LoginRequired(Exception):
    pass


async def require_user(user: CurrentUserOrNoneDep) -> User:
    if user is None:
        raise LoginRequired
    return user


CurrentUserDep = Annotated[User, Depends(require_user)]
