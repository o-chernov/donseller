import re
from pathlib import Path
from typing import Annotated, Literal, Self
from urllib.parse import urlsplit

from pydantic import BeforeValidator, Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import URL, make_url

# Переменная, которая нужна не всегда. «ИМЯ=» без значения в .env — то же,
# что её отсутствие
_empty_as_none = BeforeValidator(lambda value: value or None)
OptionalText = Annotated[str | None, _empty_as_none]
OptionalPath = Annotated[Path | None, _empty_as_none]


class Settings(BaseSettings):
    # hide_input_in_errors: если настройка неверна, приложение не запустится,
    # но в тексте ошибки (он уходит в лог) не будет значений — среди них пароли
    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8", extra="ignore", hide_input_in_errors=True
    )

    # Адрес базы в стандартном виде: postgresql://user:password@host:port/db.
    # Так его выдаёт сервер, и так же его читает entrypoint.prod.sh.
    DATABASE_URL: str

    # Допуск окружения к внешней обработке. При отключении даже сохранённые
    # условия из другой сборки и действующий ключ не разрешают запуск.
    PRODUCT_AI_READY: bool = False
    MODERATION_AI_READY: bool = False
    PRODUCT_AI_ALLOWED_PROVIDERS: list[Literal["yandex_ai_studio", "deepseek", "openai"]] = Field(
        default_factory=lambda: ["yandex_ai_studio"]
    )
    YANDEX_AI_BASE_URL: Literal["https://ai.api.cloud.yandex.net/v1"] = "https://ai.api.cloud.yandex.net/v1"
    YANDEX_AI_API_KEY: OptionalText = Field(default=None, repr=False, exclude=True)
    YANDEX_AI_FOLDER_ID: OptionalText = Field(default=None, repr=False, exclude=True)
    DEEPSEEK_BASE_URL: Literal["https://api.deepseek.com"] = "https://api.deepseek.com"
    DEEPSEEK_API_KEY: OptionalText = Field(default=None, repr=False, exclude=True)
    OPENAI_DIRECT_BASE_URL: Literal["https://api.openai.com/v1"] = "https://api.openai.com/v1"
    OPENAI_DIRECT_API_KEY: OptionalText = Field(default=None, repr=False, exclude=True)

    ENABLE_DOCS: bool
    CORS_ALLOWED_ORIGINS: list[str]
    # Адрес сайта без / на конце: из него строятся ссылки в письмах,
    # с ним сверяется заголовок Origin у форм
    FRONTEND_URL: str

    # Ключ подписи токенов (ссылки в письмах). Короткий ключ проще подобрать,
    # поэтому ключ короче 32 символов не принимаем: приложение не запустится
    SECRET_KEY: Annotated[str, Field(min_length=32)]
    # Только HS256: значение из окружения не включит другой алгоритм
    # (например, none — токены без подписи)
    ALGORITHM: Literal["HS256"]
    ACCESS_TOKEN_EXPIRE_MINUTES: int
    JWT_LEEWAY_SECONDS: int
    EMAIL_TOKEN_TTL_MINUTES: int

    REFRESH_TOKEN_EXPIRE_DAYS: int
    REFRESH_COOKIE_NAME: str
    REFRESH_COOKIE_PATH: str
    COOKIE_DOMAIN: str
    SECURE_COOKIES: bool
    SAMESITE_COOKIES: Annotated[
        Literal["lax", "strict", "none"], BeforeValidator(str.lower)
    ]

    # Почта. Шифрование всегда: порт 465 — TLS сразу (SSL), остальные — STARTTLS
    SMTP_HOST: str
    SMTP_PORT: int
    SMTP_USER: str
    SMTP_PASSWORD: str
    SMTP_FROM: str

    RABBITMQ_URL: str

    # Предел суммы временных WebP для этой БД. Ноль приостанавливает только загрузку.
    TEMPORARY_PHOTO_LIMIT_MIB: int = Field(default=1024, ge=0)

    # Где лежат постоянные файлы: s3 — бакет в облаке, на сервере; local — папка,
    # на ПК и в тестах. Что нужно каждому варианту, проверяет _check_file_storage
    FILE_STORAGE: Literal["s3", "local"]
    LOCAL_MEDIA_DIR: OptionalPath = None
    S3_ENDPOINT_URL: OptionalText = None
    S3_REGION: OptionalText = None
    S3_BUCKET: OptionalText = None
    S3_ACCESS_KEY: OptionalText = None
    S3_SECRET_KEY: OptionalText = None
    # Адрес корня бакета для браузера. Пустое значение сохраняет закрытую
    # выдачу через сайт независимо от адреса API и наличия ключей.
    PUBLIC_MEDIA_URL: OptionalText = None

    # Неполный набор настроек хранилища виден сразу при запуске, а не когда
    # первый продавец не сможет загрузить фото
    @model_validator(mode="after")
    def _check_file_storage(self) -> Self:
        required_names = {
            "s3": ("S3_ENDPOINT_URL", "S3_REGION", "S3_BUCKET", "S3_ACCESS_KEY", "S3_SECRET_KEY"),
            "local": ("LOCAL_MEDIA_DIR",),
        }[self.FILE_STORAGE]
        missing = [name for name in required_names if getattr(self, name) is None]
        if missing:
            raise ValueError(f"FILE_STORAGE={self.FILE_STORAGE}: не заданы {', '.join(missing)}")
        if self.PUBLIC_MEDIA_URL:
            base = self.PUBLIC_MEDIA_URL.removesuffix("/")
            # Только HTTPS, DNS-имя и при необходимости имя бакета в пути.
            # Адрес не должен содержать подпись, учётные данные или путь к файлу.
            valid = re.fullmatch(
                r"https://[a-zA-Z0-9-]+(?:\.[a-zA-Z0-9-]+)+(?:/[a-zA-Z0-9][a-zA-Z0-9._-]*)?", base
            )
            # На хост сайта браузер отправил бы cookie кабинета.
            if self.FILE_STORAGE != "s3" or not valid or urlsplit(base).hostname == urlsplit(self.FRONTEND_URL).hostname:
                raise ValueError("PUBLIC_MEDIA_URL: нужен отдельный HTTPS-хост бакета при FILE_STORAGE=s3")
            self.PUBLIC_MEDIA_URL = base
        return self

    # Адрес для SQLAlchemy и alembic: асинхронному драйверу нужна схема
    # postgresql+asyncpg://, поэтому меняем её здесь, а не в .env.
    # Возвращаем объект URL, а не строку: str(url) прячет пароль.
    @property
    def SQLALCHEMY_DATABASE_URL(self) -> URL:
        return make_url(self.DATABASE_URL).set(drivername="postgresql+asyncpg")


settings = Settings()  # type: ignore
