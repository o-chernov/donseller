import threading
import uuid
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import NamedTuple

import httpx2
import pytest
from conftest import (
    insert_photo,
    own_photo_id,
    seller_with_approved_trade_point,
    set_trade_point_status,
    sign_in_as,
)
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.core.file_storage import FileStorageError, LocalFileStorage, StoredFileNotFound
from app.core.s3_file_storage import S3FileStorage
from app.core.settings import Settings, settings
from app.modules.photos.domain.photo import PhotoSize, photo_file_key
from app.modules.site.features.view_photo import service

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
        # У объектов в одном старом бакете могут быть разные права чтения.
        self.public_paths: set[str] = set()
        self.objects: dict[str, bytes] | None = None
        self.content = b""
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
        read = self.command in ("GET", "HEAD")
        public_read = read and self.path in self.server.public_paths
        if not public_read and not self.headers.get("Authorization"):
            status = 403
        body = self.server.content if read and status < 400 else b""
        objects = self.server.objects
        if objects is not None and status < 400:
            if self.command == "PUT":
                objects[self.path] = self.server.requests[-1].body
            elif self.command == "DELETE":
                objects.pop(self.path, None)
            elif self.path in objects:
                body = objects[self.path]
            else:
                status = 404
        self.send_response(status)
        if status == 200 and read and self.path.endswith(".webp"):
            self.send_header("Content-Type", "image/webp")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if body and self.command != "HEAD":
            self.wfile.write(body)

    do_GET = do_HEAD = do_PUT = do_DELETE = _answer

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
    assert request.headers["cache-control"] == "private, no-store"
    authorization = request.headers["authorization"]
    assert authorization.startswith("AWS4-HMAC-SHA256 Credential=test-key-id/")
    assert "/ru-central1/s3/aws4_request" in authorization
    assert "test-secret" not in str(request)
    # Контрольных сумм нового вида нет: чужие хранилища понимают их не все
    assert not [name for name in request.headers if name.startswith("x-amz-checksum")]
    assert "content-encoding" not in request.headers


def test_s3_reads_with_a_bound_even_if_server_ignores_range(cloud: FakeCloud) -> None:
    storage = S3FileStorage()
    cloud.content = b"webp"
    assert storage.read(KEY, 4) == cloud.content
    assert cloud.requests[0].headers["range"] == "bytes=0-4"
    with pytest.raises(FileStorageError):
        storage.read(KEY, 3)
    cloud.statuses = [404]
    with pytest.raises(FileStorageError):
        storage.read(KEY, 10)
    with pytest.raises(ValueError):
        storage.read(KEY, -1)
    assert len(cloud.requests) == 3


def test_existing_object_after_closing_anonymous_reads(
    client: TestClient, cloud: FakeCloud, monkeypatch: pytest.MonkeyPatch,
) -> None:
    point = seller_with_approved_trade_point(client)
    key = f"photos/{own_photo_id()}/small.webp"
    old_url = f"{cloud.url}/{BUCKET}/{key}"
    public = f"/media/public/{key}"
    storage = S3FileStorage()
    monkeypatch.setattr(service, "get_file_storage", lambda: storage)
    client.cookies.clear()
    set_trade_point_status(point, "pending")
    # Устаревшее разрешение в бакете действует даже при закрытом адресе на сайте.
    cloud.content = b"existing object"
    cloud.public_paths.add(f"/{BUCKET}/{key}")
    assert client.get(public).status_code == client.head(public).status_code == 404
    assert not cloud.requests
    with httpx2.Client(trust_env=False) as direct:
        assert direct.get(old_url).content == cloud.content
        assert direct.head(old_url).status_code == 200
        assert direct.put(old_url, content=b"replacement").status_code == 403
        assert direct.delete(old_url).status_code == 403
        cloud.public_paths.clear()
        assert direct.get(old_url).status_code == direct.head(old_url).status_code == 403
    cloud.requests.clear()
    set_trade_point_status(point, "approved")
    response = client.get(public, follow_redirects=False)
    assert response.content == cloud.content
    assert response.headers["cache-control"] == "private, no-store"
    assert cloud.requests[-1].path == f"/{BUCKET}/{key}"
    assert cloud.requests[-1].headers["authorization"].startswith("AWS4-HMAC-SHA256 ")
    set_trade_point_status(point, "pending")
    assert client.get(public).status_code == client.head(public).status_code == 404
    assert len(cloud.requests) == 1


def _assert_unknown_keys_closed(client: TestClient, keys: list[str]) -> None:
    for key in keys:
        for prefix in ("/media/", "/media/public/", "/account/media/"):
            for method in ("GET", "HEAD"):
                response = client.request(method, prefix + key, follow_redirects=False)
                assert response.status_code == 404


@pytest.mark.parametrize("orphaned_row", [False, True], ids=["no-row", "deleted-owner"])
def test_unknown_old_keys_never_trigger_signed_reads(
    client: TestClient, cloud: FakeCloud, monkeypatch: pytest.MonkeyPatch, orphaned_row: bool,
) -> None:
    """Рядом с известным снимком есть файлы без строки Photo или без владельца и размещений."""
    seller_with_approved_trade_point(client)
    known_key = f"photos/{own_photo_id()}/small.webp"
    cloud.public_paths.add(f"/{BUCKET}/{known_key}")
    cloud.content = b"existing object"
    storage = S3FileStorage()
    monkeypatch.setattr(service, "get_file_storage", lambda: storage)
    unknown_id = uuid.UUID(insert_photo(None)) if orphaned_row else uuid.uuid4()
    keys = [photo_file_key(unknown_id, size) for size in PhotoSize]
    with httpx2.Client(base_url=cloud.url, trust_env=False) as direct:
        assert direct.get(f"/{BUCKET}/{known_key}").content == cloud.content
        for key in keys:
            path = f"/{BUCKET}/{key}"
            assert direct.get(path).status_code == direct.head(path).status_code == 403
            # Файл существует, сервер хранилища отдаёт его по подписи.
            assert storage.read(key, 128) == cloud.content
    cloud.requests.clear()
    _assert_unknown_keys_closed(client, keys)
    client.cookies.clear()
    _assert_unknown_keys_closed(client, keys)
    sign_in_as(client, "admin", "review@example.com")
    _assert_unknown_keys_closed(client, keys)
    assert not cloud.requests


def test_bounded_local_read(tmp_path: Path) -> None:
    storage = LocalFileStorage(tmp_path)
    with pytest.raises(FileStorageError):
        storage.read(KEY, 4)
    storage.save(KEY, b"webp", "image/webp")
    assert storage.read(KEY, 4) == b"webp"
    with pytest.raises(FileStorageError):
        storage.read(KEY, 3)
    with pytest.raises(ValueError):
        storage.read(KEY, 0)


def test_s3_absence_requires_a_missing_key_response(cloud: FakeCloud) -> None:
    storage = S3FileStorage()
    cloud.statuses = [403, 404]
    with pytest.raises(FileStorageError) as forbidden:
        storage.read(KEY, 1)
    assert not isinstance(forbidden.value, StoredFileNotFound)
    with pytest.raises(StoredFileNotFound):
        storage.read(KEY, 1)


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


# Настройки: неполный набор виден при запуске

S3_SETTINGS = {
    "FILE_STORAGE": "s3",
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

    assert loaded.S3_BUCKET == BUCKET
    assert loaded.PUBLIC_MEDIA_URL is None
    direct = _settings_from(monkeypatch, **S3_SETTINGS, PUBLIC_MEDIA_URL="https://images.example.org/photos-1/")
    assert direct.PUBLIC_MEDIA_URL == "https://images.example.org/photos-1"


@pytest.mark.parametrize(
    "broken",
    [
        {"S3_BUCKET": ""},
        {"S3_SECRET_KEY": ""},
        {"FILE_STORAGE": "ftp"},
        {"FILE_STORAGE": "local", "LOCAL_MEDIA_DIR": ""},
        {"PUBLIC_MEDIA_URL": "http://images.example.org"},
        {"PUBLIC_MEDIA_URL": "https://api:token@images.example.org/"},
        {"PUBLIC_MEDIA_URL": "https://images.example.org/bucket?signature=test"},
        {"PUBLIC_MEDIA_URL": "https://images.example.org/bucket#fragment"},
        {"PUBLIC_MEDIA_URL": "https://images.example.org/../internal"},
        {"FRONTEND_URL": "https://shop.example.org", "PUBLIC_MEDIA_URL": "https://SHOP.example.org/images"},
        {"FILE_STORAGE": "local", "PUBLIC_MEDIA_URL": "https://images.example.org"},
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
