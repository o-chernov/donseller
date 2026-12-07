import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import NamedTuple

import pytest
from pydantic import ValidationError

from app.core.file_storage import FileStorageError, LocalFileStorage, file_url
from app.core.s3_file_storage import S3FileStorage
from app.core.settings import Settings, settings

# Хранилища файлов: папка и S3. У S3 проверяем настоящие запросы, которые
# шлёт библиотека: вместо облака — маленький сервер на этом же компьютере

KEY = "photos/0193a/small.webp"
BUCKET = "img.example.ru"


class RecordedRequest(NamedTuple):
    method: str
    path: str
    headers: dict[str, str]
    body: bytes


class FakeCloud(ThreadingHTTPServer):
    def __init__(self) -> None:
        self.requests: list[RecordedRequest] = []
        # Ответы по очереди, дальше — 200
        self.statuses: list[int] = []
        super().__init__(("127.0.0.1", 0), FakeCloudHandler)

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.server_port}"


class FakeCloudHandler(BaseHTTPRequestHandler):
    server: FakeCloud

    def _answer(self) -> None:
        length = int(self.headers.get("Content-Length", 0))
        self.server.requests.append(
            RecordedRequest(
                self.command,
                self.path,
                {name.lower(): value for name, value in self.headers.items()},
                self.rfile.read(length),
            )
        )
        status = self.server.statuses.pop(0) if self.server.statuses else 200
        self.send_response(status)
        self.send_header("Content-Length", "0")
        self.end_headers()

    do_PUT = do_DELETE = _answer

    def log_message(self, *args: object) -> None:
        pass


@pytest.fixture
def cloud(monkeypatch: pytest.MonkeyPatch) -> Iterator[FakeCloud]:
    server = FakeCloud()
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setattr(settings, "S3_ENDPOINT_URL", server.url)
    monkeypatch.setattr(settings, "S3_REGION", "ru-central1")
    monkeypatch.setattr(settings, "S3_BUCKET", BUCKET)
    monkeypatch.setattr(settings, "S3_ACCESS_KEY", "test-key-id")
    monkeypatch.setattr(settings, "S3_SECRET_KEY", "test-secret")
    yield server
    server.shutdown()
    server.server_close()


def test_s3_saves_file_with_signature_and_cache_rules(cloud: FakeCloud) -> None:
    S3FileStorage().save(KEY, b"webp content", "image/webp")

    [request] = cloud.requests
    # Бакет — в пути, а не в имени сервера: в нём есть точки
    assert (request.method, request.path) == ("PUT", f"/{BUCKET}/{KEY}")
    assert request.body == b"webp content"
    assert request.headers["content-type"] == "image/webp"
    assert request.headers["cache-control"] == "public, max-age=31536000, immutable"
    authorization = request.headers["authorization"]
    assert authorization.startswith("AWS4-HMAC-SHA256 Credential=test-key-id/")
    assert "/ru-central1/s3/aws4_request" in authorization
    assert "test-secret" not in str(request)
    # Контрольных сумм нового вида нет: чужие хранилища понимают их не все
    assert not [name for name in request.headers if name.startswith("x-amz-checksum")]
    assert "content-encoding" not in request.headers


def test_s3_deletes_file(cloud: FakeCloud) -> None:
    cloud.statuses = [204]

    S3FileStorage().delete(KEY)

    [request] = cloud.requests
    assert (request.method, request.path) == ("DELETE", f"/{BUCKET}/{KEY}")


# Сбой на стороне облака: ещё одна попытка, и только потом ошибка
def test_s3_retries_once(cloud: FakeCloud) -> None:
    cloud.statuses = [503]

    S3FileStorage().save(KEY, b"content", "image/webp")

    assert len(cloud.requests) == 2


@pytest.mark.parametrize("status", [403, 500])
def test_s3_failure_becomes_our_error(cloud: FakeCloud, status: int) -> None:
    cloud.statuses = [status] * 4
    storage = S3FileStorage()

    with pytest.raises(FileStorageError):
        storage.save(KEY, b"content", "image/webp")
    with pytest.raises(FileStorageError):
        storage.delete(KEY)


def test_unreachable_s3_becomes_our_error(
    cloud: FakeCloud, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Порт 9 (discard) закрыт: соединиться не с кем
    monkeypatch.setattr(settings, "S3_ENDPOINT_URL", "http://127.0.0.1:9")

    with pytest.raises(FileStorageError):
        S3FileStorage().save(KEY, b"content", "image/webp")


def test_local_storage_saves_and_deletes(tmp_path: Path) -> None:
    storage = LocalFileStorage(tmp_path)

    storage.save(KEY, b"content", "image/webp")
    assert (tmp_path / KEY).read_bytes() == b"content"

    storage.delete(KEY)
    # Второй раз — не ошибка: уборка может повториться
    storage.delete(KEY)
    assert not (tmp_path / KEY).exists()


def test_local_storage_failure_becomes_our_error(tmp_path: Path) -> None:
    # На месте папки — файл: записать внутрь нельзя
    (tmp_path / "photos").write_bytes(b"")

    with pytest.raises(FileStorageError):
        LocalFileStorage(tmp_path).save(KEY, b"content", "image/webp")


def test_file_address_is_built_from_media_url(monkeypatch: pytest.MonkeyPatch) -> None:
    assert file_url(KEY) == f"/media/{KEY}"

    monkeypatch.setattr(settings, "MEDIA_URL", "https://img.example.ru")
    assert file_url(KEY) == f"https://img.example.ru/{KEY}"


# Настройки: неполный набор виден при запуске

S3_SETTINGS = {
    "FILE_STORAGE": "s3",
    "MEDIA_URL": "https://img.example.ru/",
    "S3_ENDPOINT_URL": "https://storage.yandexcloud.net",
    "S3_REGION": "ru-central1",
    "S3_BUCKET": BUCKET,
    "S3_ACCESS_KEY": "test-key-id",
    "S3_SECRET_KEY": "test-secret",
}


def _settings_from(monkeypatch: pytest.MonkeyPatch, **environment: str) -> Settings:
    for name, value in environment.items():
        monkeypatch.setenv(name, value)
    return Settings()  # type: ignore[call-arg]


def test_full_s3_settings_are_accepted(monkeypatch: pytest.MonkeyPatch) -> None:
    loaded = _settings_from(monkeypatch, **S3_SETTINGS)

    # Косая черта на конце убрана: адреса фото собираются из MEDIA_URL и пути
    assert loaded.MEDIA_URL == "https://img.example.ru"
    assert loaded.S3_BUCKET == BUCKET


@pytest.mark.parametrize(
    "broken",
    [
        {"S3_BUCKET": ""},
        {"S3_SECRET_KEY": ""},
        {"MEDIA_URL": ""},
        {"MEDIA_URL": "img.example.ru"},
        {"FILE_STORAGE": "ftp"},
        {"FILE_STORAGE": "local", "LOCAL_MEDIA_DIR": ""},
    ],
    ids=str,
)
def test_incomplete_storage_settings_stop_the_application(
    monkeypatch: pytest.MonkeyPatch, broken: dict[str, str]
) -> None:
    with pytest.raises(ValidationError) as failure:
        _settings_from(monkeypatch, **{**S3_SETTINGS, **broken})

    # Название настройки в ошибке есть, значений — нет: она уйдёт в лог
    assert next(reversed(broken)) in str(failure.value)
    assert "test-secret" not in str(failure.value)
    assert "test-key-id" not in str(failure.value)
