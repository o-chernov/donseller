from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from app.core.dependencies import SessionDep
from app.core.templating import templates
from app.modules.auth.dependencies import CurrentUserDep
from app.modules.auth.domain.user import is_user_blocked
from app.modules.management_app.domain.user_block import find_active_block

TEMPLATE = "management_app/features/blocked_notice/blocked.html"

# Страницы сайта — не часть API, в документацию их не включаем
router = APIRouter(include_in_schema=False)


# Страница заблокированного: причина, дата и контакты. Сюда ведут все разделы
# кабинета, пока аккаунт заблокирован. Незаблокированному страница не нужна.
# no-store: после выхода браузер не покажет её из кэша кнопкой «Назад»
@router.get("/account/blocked", response_class=HTMLResponse)
async def blocked_page(request: Request, session: SessionDep, user: CurrentUserDep) -> Response:
    if not is_user_blocked(user):
        return RedirectResponse("/account", status_code=303)
    return templates.TemplateResponse(
        request,
        TEMPLATE,
        {"current_user": user, "block": await find_active_block(session, user.id)},
        headers={"Cache-Control": "no-store"},
    )
