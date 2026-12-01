from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse

from app.core.templating import templates
from app.modules.auth.dependencies import require_user

# Страницы сайта — не часть API, в документацию их не включаем
router = APIRouter(include_in_schema=False)


# Личный кабинет — только для вошедших: require_user отправляет гостя на вход.
# no-store: после выхода браузер не покажет страницу из кэша кнопкой «Назад»
@router.get(
    "/account",
    response_class=HTMLResponse,
    dependencies=[Depends(require_user)],
)
def account_page(request: Request) -> HTMLResponse:
    return templates.TemplateResponse(
        request,
        "site/features/account/account.html",
        headers={"Cache-Control": "no-store"},
    )
