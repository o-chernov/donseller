from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from sqlalchemy import text
from starlette.middleware.body_limit import RequestBodyLimitMiddleware

from app.core.api_errors import (
    ApiRequestSizeMiddleware,
    api_error_response,
    install_api_error_handlers,
    is_api_request,
)
from app.core.cookies import PendingCookiesMiddleware
from app.core.database import engine
from app.core.dependencies import SessionDep
from app.core.errors import AppError
from app.core.settings import settings
from app.modules.auth.domain.errors import ActiveAccountRequired, LoginRequired, RoleNotAllowed
from app.modules.auth.features.change_password.pages import router as change_password_router
from app.modules.auth.features.confirm_email.pages import router as confirm_email_router
from app.modules.auth.features.login.pages import router as login_router
from app.modules.auth.features.logout.pages import router as logout_router
from app.modules.auth.features.password_reset.pages import router as password_reset_router
from app.modules.auth.features.register.pages import router as register_router
from app.modules.management_app.features.blocked_notice.pages import (
    router as blocked_notice_router,
)
from app.modules.management_app.features.campaigns.pages import router as campaigns_router
from app.modules.management_app.features.catalog_settings.pages import (
    router as catalog_settings_router,
)
from app.modules.management_app.features.cities.pages import router as cities_router
from app.modules.management_app.features.configure_product_by_photo.pages import (
    router as product_assistance_settings_router,
)
from app.modules.management_app.features.moderation.banner_pages import (
    router as banner_moderation_router,
)
from app.modules.management_app.features.moderation.pages import router as moderation_router
from app.modules.management_app.features.review_customer_phone.pages import (
    router as review_customer_phone_router,
)
from app.modules.management_app.features.users.pages import router as users_router
from app.modules.management_app.features.withdraw_photo.pages import router as withdraw_photo_router
from app.modules.seller_app.features.add_product.pages import router as add_product_router
from app.modules.seller_app.features.create_trade_point.pages import (
    router as create_trade_point_router,
)
from app.modules.seller_app.features.download_storefront_sign.pages import (
    router as download_storefront_sign_router,
)
from app.modules.seller_app.features.edit_customer_phone.pages import (
    router as edit_customer_phone_router,
)
from app.modules.seller_app.features.edit_product.pages import router as edit_product_router
from app.modules.seller_app.features.edit_storefront_banner.pages import (
    router as edit_storefront_banner_router,
)
from app.modules.seller_app.features.edit_trade_point.pages import (
    router as edit_trade_point_router,
)
from app.modules.seller_app.features.my_trade_point.pages import router as my_trade_point_router
from app.modules.seller_app.features.read_photo_job.api import router as read_photo_job_router
from app.modules.seller_app.features.request_product_suggestion.api import (
    router as request_product_suggestion_router,
)
from app.modules.seller_app.features.retry_photo_publication.pages import router as retry_photos_router
from app.modules.seller_app.features.set_storefront_cover.pages import (
    router as set_storefront_cover_router,
)
from app.modules.seller_app.features.upload_photo.api import router as upload_photo_router
from app.modules.site.features.account.pages import router as account_router
from app.modules.site.features.city_landing.pages import router as city_landing_router
from app.modules.site.features.home.pages import router as home_router
from app.modules.site.features.preview_storefront.pages import (
    router as preview_storefront_router,
)
from app.modules.site.features.privacy.pages import router as privacy_router
from app.modules.site.features.reveal_phone.pages import router as reveal_phone_router
from app.modules.site.features.view_photo.pages import router as view_photo_router
from app.modules.site.features.view_product.pages import router as view_product_router

# Статика сайта (CSS, скрипты, картинки). Путь строим от этого файла, чтобы
# не зависеть от папки, из которой запущено приложение
SITE_STATIC_DIR = Path(__file__).parent / "modules" / "site" / "static"

# Неверная локальная настройка не должна открыть копии через /static.
if (
    settings.FILE_STORAGE == "local" and settings.LOCAL_MEDIA_DIR is not None
    and settings.LOCAL_MEDIA_DIR.resolve().is_relative_to(SITE_STATIC_DIR.resolve())
):
    raise ValueError("LOCAL_MEDIA_DIR должна находиться вне публичной статики")

# Предел любого запроса. Самый большой честный — фото: до 5 МБ и заголовки
# формы вокруг него. Без предела файл оседал бы во временной папке,
# а она на сервере в памяти
MAX_REQUEST_BYTES = 6 * 1024 * 1024


# Статика с проверкой свежести: браузер хранит файл, но перед показом
# спрашивает, не изменился ли он (ответ 304 — без самого файла). Без этого
# браузер сам решает, сколько хранить, и после выпуска новая страница
# несколько часов показывалась бы со старыми стилями
class RevalidatedStaticFiles(StaticFiles):
    def file_response(self, *args: Any, **kwargs: Any) -> Response:
        response = super().file_response(*args, **kwargs)
        response.headers["Cache-Control"] = "no-cache"
        return response


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None]:
    yield
    await engine.dispose()


app = FastAPI(
    title="Donseller API",
    lifespan=lifespan,
    openapi_url="/openapi.json" if settings.ENABLE_DOCS else None,
)

# Слишком большой запрос отклоняем до чтения: страницам — обычным ответом 413,
# API — JSON. Добавленное раньше стоит ближе к приложению, поэтому разрешения
# CORS и cookie ниже дописываются и к этим ответам
app.add_middleware(RequestBodyLimitMiddleware, max_body_size=MAX_REQUEST_BYTES)
app.add_middleware(ApiRequestSizeMiddleware, max_body_size=MAX_REQUEST_BYTES)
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
app.include_router(withdraw_photo_router)
# Раздел «Города». Вкладка «Акции» (/account/cities/campaigns) — раньше
# страницы города /account/cities/{city_id}: иначе «campaigns» приняли бы
# за id города
app.include_router(campaigns_router)
app.include_router(cities_router)
app.include_router(catalog_settings_router)
app.include_router(product_assistance_settings_router)
app.include_router(blocked_notice_router)
# «Моя точка» продавца. /account/points/new — раньше страницы точки
# /account/points/{trade_point_id}: иначе «new» приняли бы за id точки
app.include_router(create_trade_point_router)
app.include_router(my_trade_point_router)
app.include_router(edit_trade_point_router)
app.include_router(add_product_router)
app.include_router(edit_product_router)
app.include_router(preview_storefront_router)
app.include_router(set_storefront_cover_router)
app.include_router(edit_storefront_banner_router)
app.include_router(edit_customer_phone_router)
app.include_router(download_storefront_sign_router)
app.include_router(banner_moderation_router)
app.include_router(review_customer_phone_router)
app.include_router(privacy_router)
# JSON API для скриптов страниц, позже — для мини-приложений
app.include_router(upload_photo_router)
app.include_router(request_product_suggestion_router)
app.include_router(read_photo_job_router)
app.include_router(retry_photos_router)
app.mount("/static", RevalidatedStaticFiles(directory=SITE_STATIC_DIR), name="static")

# Папку и бакет не раздаём напрямую, включая ранее загруженные копии.
app.include_router(view_photo_router)

# Ошибки под /api/ — JSON одной формы
install_api_error_handlers(app)

# Куда страница ведёт того, кому она закрыта
ACCESS_REDIRECTS = {
    # Не вошёл — на вход
    LoginRequired: "/login",
    # Аккаунт заблокирован — на страницу с причиной и контактами
    # (модуль управления)
    ActiveAccountRequired: "/account/blocked",
    # Раздел чужой роли — в свой кабинет
    RoleNotAllowed: "/account",
}


# 303: браузер откроет страницу обычным GET. API никуда не ведёт: скрипту
# нужен код ошибки, а не страница входа вместо ответа
async def answer_access_denied(request: Request, error: AppError) -> Response:
    if is_api_request(request):
        return api_error_response(error)
    return RedirectResponse(ACCESS_REDIRECTS[type(error)], status_code=303)


for access_error in ACCESS_REDIRECTS:
    app.add_exception_handler(access_error, answer_access_denied)


@app.get("/health")
async def health(session: SessionDep) -> dict[str, str]:
    await session.execute(text("SELECT 1"))
    return {"status": "ok"}


# Страницы с произвольным первым сегментом идут после API и статики.
# Неизвестный адрес под /api/ должен получить штатную JSON-ошибку до
# разбора форм и проверки доступа к витрине.
async def require_page_path(request: Request) -> None:
    if is_api_request(request):
        raise HTTPException(status_code=404)


app.include_router(view_product_router, dependencies=[Depends(require_page_path)])
app.include_router(reveal_phone_router, dependencies=[Depends(require_page_path)])
# Лендинг города и витрина делят последний маршрут на корне сайта.
app.include_router(city_landing_router)
