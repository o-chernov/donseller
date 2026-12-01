from datetime import UTC, datetime
from typing import Annotated

from fastapi import Depends, Request

from app.core.database import SessionDep
from app.modules.auth.domain.errors import AccountBlocked
from app.modules.auth.domain.user import User, ensure_user_can_sign_in
from app.modules.auth.domain.user_session import extend_session_if_due, find_active_session
from app.modules.auth.session_cookie import (
    queue_session_cookie,
    queue_session_cookie_deletion,
    read_session_token,
)

# Зависимости FastAPI, которые модуль auth даёт другим модулям


# Текущий пользователь по cookie сессии или None для гостя. Гость без cookie
# не стоит ни одного запроса к базе. Недействительную cookie убираем.
# Раз в сутки срок сессии продлевается до 30 дней — вместе с cookie
async def get_current_user(request: Request, session: SessionDep) -> User | None:
    token = read_session_token(request)
    if token is None:
        return None

    now = datetime.now(UTC)
    found = await find_active_session(session, token, now)
    if found is None:
        queue_session_cookie_deletion(request)
        return None

    user_session, user = found
    try:
        ensure_user_can_sign_in(user)
    except AccountBlocked:
        queue_session_cookie_deletion(request)
        return None

    if extend_session_if_due(user_session, now):
        await session.commit()
        queue_session_cookie(request, token)
    return user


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
