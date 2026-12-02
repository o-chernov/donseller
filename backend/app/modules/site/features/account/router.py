from dataclasses import dataclass

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from app.core.templating import templates
from app.modules.auth.dependencies import CurrentUserDep
from app.modules.auth.domain.user import User, UserRole

# Уведомления, с которыми сюда возвращают другие страницы
# (/account?notice=…). Текст каждого — в шаблоне, неизвестные не показываем
ACCOUNT_NOTICES = frozenset({"confirmation_sent", "resend_limited", "password_changed"})

SECTION_TEMPLATES_DIR = "site/features/account"


# Раздел кабинета: адрес, название в меню, иконка
# (имя из site/templates/icons.html) и шаблон страницы
@dataclass(frozen=True)
class AccountSection:
    path: str
    title: str
    icon: str
    template: str


# Главная кабинета у каждой роли своя, а адрес у всех один — /account
SELLER_POINT = AccountSection(
    "/account", "Моя точка", "store", f"{SECTION_TEMPLATES_DIR}/point.html"
)
BUYER_CATALOG = AccountSection(
    "/account", "Каталог", "catalog", f"{SECTION_TEMPLATES_DIR}/catalog.html"
)
MANAGEMENT = AccountSection(
    "/account", "Управление", "shield", f"{SECTION_TEMPLATES_DIR}/management.html"
)
MESSAGES = AccountSection(
    "/account/messages", "Сообщения", "message", f"{SECTION_TEMPLATES_DIR}/messages.html"
)
SETTINGS = AccountSection(
    "/account/settings", "Настройки", "settings", f"{SECTION_TEMPLATES_DIR}/settings.html"
)

# Меню каждой роли по порядку, первый раздел — главная кабинета.
# По этому же списку проверяется доступ: раздела нет в меню роли — нет и доступа
ACCOUNT_MENU_BY_ROLE: dict[UserRole, tuple[AccountSection, ...]] = {
    UserRole.SELLER: (SELLER_POINT, MESSAGES, SETTINGS),
    UserRole.BUYER: (BUYER_CATALOG, MESSAGES, SETTINGS),
    UserRole.ADMIN: (MANAGEMENT, SETTINGS),
}

# Страницы сайта — не часть API, в документацию их не включаем
router = APIRouter(include_in_schema=False)


# Страница раздела. Чужой раздел не показываем, а ведём на свою главную кабинета.
# no-store: после выхода браузер не покажет страницу из кэша кнопкой «Назад»
def _section_page(
    request: Request, user: User, section: AccountSection, notice: str | None
) -> Response:
    menu = ACCOUNT_MENU_BY_ROLE[user.role]
    if section not in menu:
        return RedirectResponse("/account", status_code=303)
    return templates.TemplateResponse(
        request,
        section.template,
        {
            "current_user": user,
            "menu": menu,
            "current_section": section,
            "notice": notice if notice in ACCOUNT_NOTICES else None,
        },
        headers={"Cache-Control": "no-store"},
    )


# Личный кабинет — только для вошедших: CurrentUserDep отправляет гостя на вход.
# Главная — первый раздел меню роли
@router.get("/account", response_class=HTMLResponse)
async def account_home_page(
    request: Request, user: CurrentUserDep, notice: str | None = None
) -> Response:
    return _section_page(request, user, ACCOUNT_MENU_BY_ROLE[user.role][0], notice)


@router.get("/account/messages", response_class=HTMLResponse)
async def messages_page(
    request: Request, user: CurrentUserDep, notice: str | None = None
) -> Response:
    return _section_page(request, user, MESSAGES, notice)


@router.get("/account/settings", response_class=HTMLResponse)
async def settings_page(
    request: Request, user: CurrentUserDep, notice: str | None = None
) -> Response:
    return _section_page(request, user, SETTINGS, notice)
