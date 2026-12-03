from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Form, Request
from fastapi.responses import RedirectResponse

from app.core.csrf import is_csrf_valid
from app.core.dependencies import SessionDep
from app.modules.auth.features.logout.service import log_out
from app.modules.auth.session_cookie import delete_session_cookie, read_session_token

# Страницы сайта — не часть API, в документацию их не включаем
router = APIRouter(include_in_schema=False)


# Выход — только формой POST с CSRF-токеном: GET-ссылку мог бы открыть чужой
# сайт или предзагрузить браузер. Без верного токена ничего не делаем
@router.post("/logout")
async def logout_form(
    request: Request,
    session: SessionDep,
    csrf_token: Annotated[str, Form()] = "",
) -> RedirectResponse:
    if not is_csrf_valid(request, csrf_token):
        return RedirectResponse("/account", status_code=303)

    await log_out(session, read_session_token(request), datetime.now(UTC))
    response = RedirectResponse("/", status_code=303)
    delete_session_cookie(response)
    return response
