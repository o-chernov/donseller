from pathlib import Path
from typing import Annotated, Literal, Self

from pydantic import AfterValidator, BeforeValidator, Field, model_validator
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

    # Где лежат файлы (фото): s3 — бакет в облаке, на сервере; local — папка,
    # на ПК и в тестах. Что нужно каждому варианту, проверяет _check_file_storage
    FILE_STORAGE: Literal["s3", "local"]
    # Адрес, с которого браузер берёт файлы, без / на конце. На сервере — свой
    # домен только для файлов, на ПК — путь этого же сайта (/media)
    MEDIA_URL: Annotated[
        str, Field(pattern=r"^(https?://|/)\S+$"), AfterValidator(lambda url: url.rstrip("/"))
    ]
    LOCAL_MEDIA_DIR: OptionalPath = None
    S3_ENDPOINT_URL: OptionalText = None
    S3_REGION: OptionalText = None
    S3_BUCKET: OptionalText = None
    S3_ACCESS_KEY: OptionalText = None
    S3_SECRET_KEY: OptionalText = None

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
        return self

    # Адрес для SQLAlchemy и alembic: асинхронному драйверу нужна схема
    # postgresql+asyncpg://, поэтому меняем её здесь, а не в .env.
    # Возвращаем объект URL, а не строку: str(url) прячет пароль.
    @property
    def SQLALCHEMY_DATABASE_URL(self) -> URL:
        return make_url(self.DATABASE_URL).set(drivername="postgresql+asyncpg")


settings = Settings()  # type: ignore
