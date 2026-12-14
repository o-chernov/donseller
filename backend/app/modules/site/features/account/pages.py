from dataclasses import dataclass
from typing import Annotated

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from app.core.templating import templates
from app.modules.auth.dependencies import ActiveUserDep, require_role
from app.modules.auth.domain.user import User, UserRole

# Уведомления, с которыми сюда возвращают другие страницы
# (/account?notice=…). Текст каждого — в шаблоне, неизвестные не показываем
ACCOUNT_NOTICES = frozenset({"confirmation_sent", "resend_limited", "password_changed"})


# Раздел кабинета в меню: адрес, название и иконка
# (имя из site/templates/icons.html)
@dataclass(frozen=True)
class AccountSection:
    path: str
    title: str
    icon: str

    # Открыт ли раздел: адрес совпадает или вложен в него
    # (/account/settings/password — это «Настройки»). Главная /account
    # подсвечивается только сама, иначе она была бы открыта всегда
    def is_current(self, path: str) -> bool:
        if path == self.path:
            return True
        return self.path != "/account" and path.startswith(self.path + "/")


# Главная кабинета покупателя — /account. У продавца главная — «Моя точка»
# модуля seller_app, туда /account и ведёт
SELLER_TRADE_POINT = AccountSection("/account/points", "Моя точка", "store")
BUYER_CATALOG = AccountSection("/account", "Каталог", "catalog")
USERS = AccountSection("/account/users", "Пользователи", "users")
MODERATION = AccountSection("/account/moderation", "Проверка", "shield")
CITIES = AccountSection("/account/cities", "Города", "map-pin")
CATALOG_SETTINGS = AccountSection("/account/catalog", "Каталог", "catalog")
MESSAGES = AccountSection("/account/messages", "Сообщения", "message")
SETTINGS = AccountSection("/account/settings", "Настройки", "settings")

# Меню каждой роли по порядку, первый раздел — главная кабинета.
# Доступ к разделам проверяют зависимости auth у каждого адреса,
# а совпадение меню с доступом — тест
ACCOUNT_MENU_BY_ROLE: dict[UserRole, tuple[AccountSection, ...]] = {
    UserRole.SELLER: (SELLER_TRADE_POINT, MESSAGES, SETTINGS),
    UserRole.BUYER: (BUYER_CATALOG, MESSAGES, SETTINGS),
    UserRole.ADMIN: (USERS, MODERATION, CITIES, CATALOG_SETTINGS, SETTINGS),
}

# Главные страницы, которые рисует этот модуль. У продавца и админа главная —
# раздел другого модуля («Моя точка», «Пользователи»), туда /account и ведёт
HOME_TEMPLATES = {
    UserRole.BUYER: "site/features/account/catalog.html",
}


def account_menu(role: UserRole) -> tuple[AccountSection, ...]:
    return ACCOUNT_MENU_BY_ROLE[role]


# Меню нужно страницам кабинета из любого модуля (auth, management_app).
# Функция в шаблонах избавляет их от импорта модуля site
templates.env.globals["account_menu"] = account_menu

SellerOrBuyerDep = Annotated[User, Depends(require_role(UserRole.SELLER, UserRole.BUYER))]

# Страницы сайта — не часть API, в документацию их не включаем
router = APIRouter(include_in_schema=False)


# Страница кабинета. no-store: после выхода браузер не покажет её из кэша
# кнопкой «Назад»
def _page(request: Request, user: User, template_name: str, notice: str | None) -> Response:
    return templates.TemplateResponse(
        request,
        template_name,
        {"current_user": user, "notice": notice if notice in ACCOUNT_NOTICES else None},
        headers={"Cache-Control": "no-store"},
    )


# Главная кабинета. Гостя ActiveUserDep ведёт на вход, заблокированного —
# на страницу с причиной блокировки. Главную из другого модуля (у админа)
# открываем редиректом, уведомление передаём дальше
@router.get("/account", response_class=HTMLResponse)
async def account_home_page(
    request: Request, user: ActiveUserDep, notice: str | None = None
) -> Response:
    template_name = HOME_TEMPLATES.get(user.role)
    if template_name is None:
        home_path = ACCOUNT_MENU_BY_ROLE[user.role][0].path
        notice_query = f"?notice={notice}" if notice in ACCOUNT_NOTICES else ""
        return RedirectResponse(home_path + notice_query, status_code=303)
    return _page(request, user, template_name, notice)


@router.get("/account/messages", response_class=HTMLResponse)
async def messages_page(
    request: Request, user: SellerOrBuyerDep, notice: str | None = None
) -> Response:
    return _page(request, user, "site/features/account/messages.html", notice)


@router.get("/account/settings", response_class=HTMLResponse)
async def settings_page(
    request: Request, user: ActiveUserDep, notice: str | None = None
) -> Response:
    return _page(request, user, "site/features/account/settings.html", notice)
