from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import RedirectResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import text

from app.core.cookies import PendingCookiesMiddleware
from app.core.database import engine
from app.core.dependencies import SessionDep
from app.core.settings import settings
from app.modules.auth.dependencies import ActiveAccountRequired, LoginRequired, RoleNotAllowed
from app.modules.auth.features.change_password.pages import router as change_password_router
from app.modules.auth.features.confirm_email.pages import router as confirm_email_router
from app.modules.auth.features.login.pages import router as login_router
from app.modules.auth.features.logout.pages import router as logout_router
from app.modules.auth.features.password_reset.pages import router as password_reset_router
from app.modules.auth.features.register.pages import router as register_router
from app.modules.management_app.features.blocked_notice.pages import (
    router as blocked_notice_router,
)
from app.modules.management_app.features.moderation.pages import router as moderation_router
from app.modules.management_app.features.users.pages import router as users_router
from app.modules.seller_app.features.add_product.pages import router as add_product_router
from app.modules.seller_app.features.create_trade_point.pages import (
    router as create_trade_point_router,
)
from app.modules.seller_app.features.edit_product.pages import router as edit_product_router
from app.modules.seller_app.features.edit_trade_point.pages import (
    router as edit_trade_point_router,
)
from app.modules.seller_app.features.my_trade_point.pages import router as my_trade_point_router
from app.modules.site.features.account.pages import router as account_router
from app.modules.site.features.home.pages import router as home_router
from app.modules.site.features.privacy.pages import router as privacy_router

# Статика сайта (CSS, картинки). Путь строим от этого файла, чтобы не зависеть
# от папки, из которой запущено приложение
SITE_STATIC_DIR = Path(__file__).parent / "modules" / "site" / "static"


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None]:
    yield
    await engine.dispose()


app = FastAPI(
    title="Donseller API",
    lifespan=lifespan,
    openapi_url="/openapi.json" if settings.ENABLE_DOCS else None,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.CORS_ALLOWED_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)
# Cookie, которые просят выставить зависимости (сессия, CSRF-токен)
app.add_middleware(PendingCookiesMiddleware)

# Страницы сайта donseller.ru и их статика
app.include_router(home_router)
app.include_router(register_router)
app.include_router(login_router)
app.include_router(logout_router)
app.include_router(confirm_email_router)
app.include_router(password_reset_router)
app.include_router(account_router)
app.include_router(change_password_router)
app.include_router(users_router)
app.include_router(moderation_router)
app.include_router(blocked_notice_router)
# «Моя точка» продавца. /account/points/new — раньше страницы точки
# /account/points/{trade_point_id}: иначе «new» приняли бы за id точки
app.include_router(create_trade_point_router)
app.include_router(my_trade_point_router)
app.include_router(edit_trade_point_router)
app.include_router(add_product_router)
app.include_router(edit_product_router)
app.include_router(privacy_router)
app.mount("/static", StaticFiles(directory=SITE_STATIC_DIR), name="static")


# Страница только для вошедших, а посетитель не вошёл — ведём на вход.
# 303: браузер откроет /login обычным GET
@app.exception_handler(LoginRequired)
async def redirect_to_login(request: Request, exc: LoginRequired) -> RedirectResponse:
    return RedirectResponse("/login", status_code=303)


# Раздел кабинета, а аккаунт заблокирован — на страницу с причиной
# и контактами (модуль управления)
@app.exception_handler(ActiveAccountRequired)
async def redirect_to_blocked_notice(
    request: Request, exc: ActiveAccountRequired
) -> RedirectResponse:
    return RedirectResponse("/account/blocked", status_code=303)


# Раздел чужой роли — в свой кабинет
@app.exception_handler(RoleNotAllowed)
async def redirect_to_own_account(request: Request, exc: RoleNotAllowed) -> RedirectResponse:
    return RedirectResponse("/account", status_code=303)


@app.get("/health")
async def health(session: SessionDep) -> dict[str, str]:
    await session.execute(text("SELECT 1"))
    return {"status": "ok"}
