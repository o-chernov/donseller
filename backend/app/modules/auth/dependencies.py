from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Annotated

from fastapi import Depends, Request

from app.core.dependencies import SessionDep
from app.modules.auth.domain.user import User, UserRole, is_user_blocked
from app.modules.auth.features.current_user.service import find_signed_in_user
from app.modules.auth.session_cookie import (
    queue_session_cookie,
    queue_session_cookie_deletion,
    read_session_token,
)

# Зависимости FastAPI, которые модуль auth даёт другим модулям.
# Исключения ниже точка сборки (main.py) превращает в редиректы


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


# Страница только для вошедших — main.py ведёт гостя на вход
class LoginRequired(Exception):
    pass


async def require_user(user: CurrentUserOrNoneDep) -> User:
    if user is None:
        raise LoginRequired
    return user


# Вошедший, в том числе заблокированный: ему открыты только выход
# и страница с причиной блокировки
CurrentUserDep = Annotated[User, Depends(require_user)]


# Страница только для незаблокированных — main.py ведёт заблокированного
# на страницу с причиной блокировки
class ActiveAccountRequired(Exception):
    pass


async def require_active_user(user: CurrentUserDep) -> User:
    if is_user_blocked(user):
        raise ActiveAccountRequired
    return user


# Вошедший и не заблокированный: так закрыты все разделы кабинета
ActiveUserDep = Annotated[User, Depends(require_active_user)]


# Страница только для некоторых ролей — main.py ведёт в свой кабинет
class RoleNotAllowed(Exception):
    pass


# Зависимость «незаблокированный пользователь с одной из ролей».
# Доступ проверяется на сервере у каждого адреса, а не скрытым пунктом меню
def require_role(*roles: UserRole) -> Callable[[User], Awaitable[User]]:
    allowed_roles = frozenset(roles)

    async def require_user_with_role(user: ActiveUserDep) -> User:
        if user.role not in allowed_roles:
            raise RoleNotAllowed
        return user

    return require_user_with_role


AdminDep = Annotated[User, Depends(require_role(UserRole.ADMIN))]
SellerDep = Annotated[User, Depends(require_role(UserRole.SELLER))]
