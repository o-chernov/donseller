from contextlib import closing
from functools import cached_property
from typing import Any

import boto3.session
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

from app.core.file_storage import PUBLIC_FILE_PREFIX, FileStorage, FileStorageError, StoredFileNotFound
from app.core.settings import settings

# Хранилище S3: бакет в Яндекс Облаке. Прокладка к библиотеке boto3 — больше
# она не используется нигде (проверяет tests/test_architecture.py). Подойдёт
# любой сервис с тем же протоколом: меняются только настройки S3_*

# Изъятие должно работать и при повторном обращении по сохранённой ссылке.
# Клиент может проверить ETag вместо загрузки тех же байтов заново.
_PUBLIC_CACHE_CONTROL = "public, max-age=0, must-revalidate"

_CLIENT_CONFIG = Config(
    signature_version="s3v4",
    # Адрес вида <хранилище>/<бакет>/<файл>. В имени бакета есть точки
    # (img.example.ru), и адрес вида <бакет>.<хранилище> не прошёл бы
    # проверку сертификата
    s3={"addressing_style": "path"},
    # Продавец ждёт ответа на экране: на один файл — не больше 20 секунд
    connect_timeout=3,
    read_timeout=7,
    retries={"total_max_attempts": 2, "mode": "standard"},
    # Контрольные суммы нового вида понимает не каждый S3, кроме самого AWS
    request_checksum_calculation="when_required",
    response_checksum_validation="when_required",
)


class S3FileStorage(FileStorage):
    # Клиент создаётся при первом обращении. Celery разделяет процессы после
    # импорта, и у каждого должен быть свой клиент со своими соединениями.
    # Пользоваться клиентом из разных потоков можно
    @cached_property
    def _client(self) -> Any:
        return boto3.session.Session().client(
            "s3",
            endpoint_url=settings.S3_ENDPOINT_URL,
            region_name=settings.S3_REGION,
            aws_access_key_id=settings.S3_ACCESS_KEY,
            aws_secret_access_key=settings.S3_SECRET_KEY,
            config=_CLIENT_CONFIG,
        )

    def read(self, key: str, max_bytes: int) -> bytes:
        """Лишний байт отличает слишком большой объект от ровно допустимого."""
        if max_bytes <= 0:
            raise ValueError("Нужен положительный предел чтения")
        try:
            response = self._client.get_object(
                Bucket=settings.S3_BUCKET, Key=key, Range=f"bytes=0-{max_bytes}"
            )
            with closing(response["Body"]) as source:
                content = source.read(max_bytes + 1)
        except ClientError as error:
            if error.response.get("Error", {}).get("Code") in ("NoSuchKey", "404"):
                raise StoredFileNotFound("файл отсутствует") from error
            raise FileStorageError("файл не прочитан") from error
        except (BotoCoreError, OSError) as error:
            raise FileStorageError("файл не прочитан") from error
        if len(content) > max_bytes or len(content) != response.get("ContentLength", len(content)):
            raise FileStorageError("файл слишком большой или получен не целиком")
        return content

    def save(self, key: str, content: bytes, content_type: str) -> None:
        try:
            self._client.put_object(
                Bucket=settings.S3_BUCKET,
                Key=key,
                Body=content,
                ContentType=content_type,
                CacheControl=_PUBLIC_CACHE_CONTROL if key.startswith(PUBLIC_FILE_PREFIX) else "private, no-store",
            )
        except (BotoCoreError, ClientError) as error:
            raise FileStorageError(f"файл {key} не записан") from error

    def delete(self, key: str) -> None:
        try:
            self._client.delete_object(Bucket=settings.S3_BUCKET, Key=key)
        except (BotoCoreError, ClientError) as error:
            raise FileStorageError(f"файл {key} не удалён") from error
