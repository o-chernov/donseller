from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse

from app.core.templating import templates
from app.modules.auth.dependencies import CurrentUserDep

# Уведомления, с которыми сюда возвращают другие страницы
# (/account?notice=…). Текст каждого — в шаблоне, неизвестные не показываем
ACCOUNT_NOTICES = frozenset({"confirmation_sent", "resend_limited", "password_changed"})

# Страницы сайта — не часть API, в документацию их не включаем
router = APIRouter(include_in_schema=False)


# Личный кабинет — только для вошедших: CurrentUserDep отправляет гостя на вход.
# no-store: после выхода браузер не покажет страницу из кэша кнопкой «Назад»
@router.get("/account", response_class=HTMLResponse)
async def account_page(
    request: Request, user: CurrentUserDep, notice: str | None = None
) -> HTMLResponse:
    return templates.TemplateResponse(
        request,
        "site/features/account/account.html",
        {
            "current_user": user,
            "notice": notice if notice in ACCOUNT_NOTICES else None,
        },
        headers={"Cache-Control": "no-store"},
    )
