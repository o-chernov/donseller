"""Проверенные подключения. Имена удалённых моделей и секреты задаёт только сервер."""

import re
from dataclasses import dataclass, field
from enum import StrEnum

from app.core.settings import settings


class Provider(StrEnum):
    DEEPSEEK = "deepseek"
    YANDEX = "yandex_ai_studio"

    @property
    def label(self) -> str:
        """Получатель материалов. Название модели может совпадать у разных поставщиков."""
        return PROVIDER_LABELS[self]


PROVIDER_LABELS = {
    Provider.YANDEX: "Yandex AI Studio",
    Provider.DEEPSEEK: "DeepSeek напрямую",
}


class ModelKey(StrEnum):
    PRIMARY = "primary"
    YANDEX_FLASH = "yandex_flash"
    YANDEX_GLM = "yandex_glm"


@dataclass(frozen=True)
class ModelProfile:
    key: ModelKey
    provider: Provider
    label: str
    remote_model: str
    max_photos: int = 5
    version: int = 1


PROFILES = (
    ModelProfile(ModelKey.PRIMARY, Provider.DEEPSEEK, "DeepSeek Flash", "deepseek-flash"),
    ModelProfile(ModelKey.YANDEX_FLASH, Provider.YANDEX, "DeepSeek V4.1 Flash", "deepseek-v4.1-flash"),
    ModelProfile(ModelKey.YANDEX_GLM, Provider.YANDEX, "GLM 5.4", "glm-5.4"),
)


@dataclass(frozen=True)
class Connection:
    api_key: str = field(repr=False)
    base_url: str
    model: str
    project: str | None = field(default=None, repr=False)
    timeout_seconds: int = 30


def connection_for(key: ModelKey) -> Connection | None:
    """Общий допуск окружения, без запроса в сеть и подстановки чужого ключа."""
    profile = next((option for option in PROFILES if option.key == key), None)
    if not profile or not settings.PRODUCT_AI_READY or profile.provider not in settings.PRODUCT_AI_ALLOWED_PROVIDERS:
        return None
    if profile.provider == Provider.YANDEX:
        folder = settings.YANDEX_AI_FOLDER_ID
        token = (settings.YANDEX_AI_API_KEY or "").strip()
        if token and folder and re.fullmatch(r"[a-zA-Z0-9_-]{1,128}", folder):
            return Connection(token, settings.YANDEX_AI_BASE_URL, f"gpt://{folder}/{profile.remote_model}", folder)
    if profile.provider == Provider.DEEPSEEK and (token := (settings.DEEPSEEK_API_KEY or "").strip()):
        return Connection(token, settings.DEEPSEEK_BASE_URL, profile.remote_model)
    return None
