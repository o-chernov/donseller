from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import RedirectResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import text

from app.core.database import SessionDep, engine
from app.core.settings import settings
from app.modules.auth.dependencies import LoginRequired
from app.modules.auth.features.login.router import router as login_router
from app.modules.auth.features.register.router import router as register_router
from app.modules.site.features.account.router import router as account_router
from app.modules.site.features.home.router import router as home_router
from app.modules.site.features.privacy.router import router as privacy_router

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

# Страницы сайта donseller.ru и их статика
app.include_router(home_router)
app.include_router(register_router)
app.include_router(login_router)
app.include_router(account_router)
app.include_router(privacy_router)
app.mount("/static", StaticFiles(directory=SITE_STATIC_DIR), name="static")


# Страница только для вошедших, а посетитель не вошёл — ведём на вход.
# 303: браузер откроет /login обычным GET
@app.exception_handler(LoginRequired)
async def redirect_to_login(request: Request, exc: LoginRequired) -> RedirectResponse:
    return RedirectResponse("/login", status_code=303)


@app.get("/health")
async def health(session: SessionDep) -> dict[str, str]:
    await session.execute(text("SELECT 1"))
    return {"status": "ok"}
