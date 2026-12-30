import asyncio
import io
import time
import uuid
from pathlib import Path

import pytest
from conftest import MEDIA_DIR, confirm_email, csrf_token_from, query, register
from fastapi.testclient import TestClient
from photo_files import (
    EXIF_DESCRIPTION,
    EXIF_GPS,
    EXIF_ORIENTATION,
    jpeg,
    opened,
    picture,
)
from PIL import Image

from app.core import images
from app.core.database import engine
from app.core.file_storage import get_file_storage
from app.core.settings import settings
from app.main import MAX_REQUEST_BYTES, app
from app.modules.photos.domain import photo_intake
from app.modules.seller_app.features.upload_photo import service as upload_service

# Загрузка фото: POST /api/photos. Какой файл принимается, что сохраняется,
# кому можно и что отвечает API на каждую ошибку

UPLOAD_PATH = "/api/photos"


# Продавец с подтверждённым email
@pytest.fixture
def seller(client: TestClient) -> TestClient:
    register(client)
    confirm_email()
    return client


def _upload(client: TestClient, content: bytes, *, filename: str = "IMG_0001.jpg", **headers: str):
    headers.setdefault("X-CSRF-Token", csrf_token_from(client, "/account/settings"))
    return client.post(
        UPLOAD_PATH, files={"file": (filename, content, "image/jpeg")}, headers=headers
    )


# Ошибка API: JSON одной формы. Возвращает параметры
def _assert_api_error(response, status_code: int, code: str) -> dict:
    assert response.status_code == status_code, response.text
    assert response.headers["content-type"] == "application/json"
    body = response.json()
    assert list(body) == ["error"]
    assert set(body["error"]) == {"code", "params", "request_id"}
    assert body["error"]["code"] == code
    assert body["error"]["request_id"]
    return body["error"]["params"]


def _photo_files(photo_id: str) -> dict[str, bytes]:
    rows = query(
        "SELECT size, content FROM temporary_photo_files WHERE photo_id=:id", id=uuid.UUID(photo_id)
    )
    return {f"{row['size']}.webp": row["content"] for row in rows}


# Что сохраняется


def test_photo_is_saved_in_three_sizes(seller: TestClient) -> None:
    response = _upload(seller, jpeg(2000, 1500))

    assert response.status_code == 201
    photo = response.json()
    photo_id = photo["id"]
    assert photo == {
        "id": photo_id,
        "small_url": f"/account/media/photos/{photo_id}/small.webp",
        "medium_url": f"/account/media/photos/{photo_id}/medium.webp",
        "large_url": f"/account/media/photos/{photo_id}/large.webp",
        "width": 1600,
        "height": 1200,
    }
    files = _photo_files(photo_id)
    assert {name: opened(content).size for name, content in files.items()} == {
        "large.webp": (1600, 1200),
        "medium.webp": (640, 480),
        "small.webp": (320, 240),
    }
    assert {opened(content).format for content in files.values()} == {"WEBP"}
    assert not (MEDIA_DIR / "photos" / photo_id).exists()
    for size in ("small", "medium", "large"):
        opened_photo = seller.get(photo[f"{size}_url"])
        assert opened_photo.status_code == 200
        assert opened_photo.headers["content-type"] == "image/webp"
        assert opened_photo.content == files[f"{size}.webp"]
    # Запись в базе: чьё фото, размер большой копии, пока нигде не стоит
    [row] = query("SELECT uploaded_by, width, height, unused_since, file_source FROM photos")
    assert row["file_source"] == "temporary"
    [user] = query("SELECT id FROM users")
    assert row["uploaded_by"] == user["id"]
    assert (row["width"], row["height"]) == (1600, 1200)
    assert row["unused_since"] is not None


def test_draft_is_inaccessible_after_sign_out(seller: TestClient) -> None:
    photo = _upload(seller, jpeg(800, 600)).json()
    seller.cookies.clear()
    for size in ("small", "medium", "large"):
        for path in (
            photo[f"{size}_url"],
            f"/media/photos/{photo['id']}/{size}.webp",
            f"/media/public/photos/{photo['id']}/{size}.webp",
        ):
            assert seller.get(path, follow_redirects=False).status_code == 404
            assert seller.head(path, follow_redirects=False).status_code == 404


def test_small_photo_is_not_enlarged(seller: TestClient) -> None:
    photo = _upload(seller, jpeg(512, 512)).json()

    assert (photo["width"], photo["height"]) == (512, 512)
    sizes = {name: opened(content).size for name, content in _photo_files(photo["id"]).items()}
    assert sizes == {
        "large.webp": (512, 512),
        "medium.webp": (512, 512),
        "small.webp": (320, 320),
    }


def test_photo_taken_sideways_is_turned_upright(seller: TestClient) -> None:
    exif = Image.Exif()
    # 6 — «поверни на 90° по часовой»: так пишет телефон, снимавший вертикально
    exif[EXIF_ORIENTATION] = 6

    photo = _upload(seller, jpeg(1600, 1200, exif=exif)).json()

    assert (photo["width"], photo["height"]) == (1200, 1600)


# Координаты съёмки — это домашний адрес продавца «из дома»
def test_location_and_hidden_data_are_dropped(seller: TestClient) -> None:
    exif = Image.Exif()
    exif[EXIF_DESCRIPTION] = "secret-note"
    exif.get_ifd(EXIF_GPS).update({1: "N", 2: (48.0, 0.0, 30.0), 3: "E", 4: (37.0, 48.0, 15.0)})
    content = jpeg(800, 600, exif=exif, comment=b"secret-comment", icc_profile=b"secret-profile")
    assert b"secret-note" in content and b"secret-comment" in content
    # И хвост после картинки: так прячут чужие данные
    content += b"<script>secret-tail</script>"

    photo = _upload(seller, content).json()

    for name, saved in _photo_files(photo["id"]).items():
        assert b"secret" not in saved, name
        assert not {b"EXIF", b"ICCP", b"XMP "} & {saved[i : i + 4] for i in range(len(saved))}, name
        assert dict(opened(saved).getexif()) == {}


def test_grayscale_and_cmyk_photos_are_accepted(seller: TestClient) -> None:
    for mode in ("L", "CMYK"):
        buffer = io.BytesIO()
        picture(800, 600).convert(mode).save(buffer, "JPEG")

        assert _upload(seller, buffer.getvalue()).status_code == 201, mode


# Имя файла от человека никуда не попадает
def test_file_name_is_made_by_server(seller: TestClient) -> None:
    response = _upload(seller, jpeg(600, 600), filename="../../../evil<script>.php")

    assert response.status_code == 201
    uuid.UUID(response.json()["id"])
    assert not [path for path in MEDIA_DIR.rglob("*") if "evil" in path.name]


# Какой файл не принимается


@pytest.mark.parametrize(
    ("width", "height"),
    [
        (399, 399),
        (1600, 300),
        # Панорама: в большой копии 1600 точек по длинной стороне останется
        # 320 по короткой
        (3000, 600),
    ],
)
def test_small_or_stretched_photo_is_rejected(seller: TestClient, width: int, height: int) -> None:
    response = _upload(seller, jpeg(width, height))

    assert _assert_api_error(response, 400, "PHOTOS_TOO_SMALL") == {"min_side": 400}
    assert query("SELECT id FROM photos") == []


def test_smallest_allowed_photo_is_accepted(seller: TestClient) -> None:
    assert _upload(seller, jpeg(400, 400)).status_code == 201
    assert _upload(seller, jpeg(1600, 400)).status_code == 201


def _truncated_jpeg() -> bytes:
    content = jpeg()
    return content[: len(content) // 2]


def _png() -> bytes:
    buffer = io.BytesIO()
    picture(800, 600).save(buffer, "PNG")
    return buffer.getvalue()


# Ловушки для процессора: файл небольшой, а разбирать его пришлось бы секундами


# Вставить в заголовок JPEG, сразу после начала файла
def _with_header_parts(parts: bytes) -> bytes:
    content = jpeg(800, 600)
    return content[:2] + parts + content[2:]


# Сотня проходов по несколько байт
def _jpeg_with_many_scans() -> bytes:
    comment = b"\xff\xda" * 60
    return _with_header_parts(b"\xff\xfe" + (len(comment) + 2).to_bytes(2, "big") + comment)


# Полмиллиона крошечных кусков EXIF: библиотека склеивает их по одному
def _jpeg_with_many_exif_parts() -> bytes:
    part = b"\xff\xe1" + (10).to_bytes(2, "big") + b"Exif\x00\x00" + b"MM"
    return _with_header_parts(part * 400_000)


@pytest.mark.parametrize(
    "content",
    [
        pytest.param(b"", id="empty"),
        pytest.param(b"<html><script>alert(1)</script></html>", id="html"),
        pytest.param(_png(), id="png"),
        pytest.param(_truncated_jpeg(), id="truncated"),
        pytest.param(b"\xff\xd8\xff\xe0" + b"\x00" * 500, id="broken"),
        pytest.param(_jpeg_with_many_scans(), id="many scans"),
        pytest.param(_jpeg_with_many_exif_parts(), id="many exif parts"),
        pytest.param(_with_header_parts(b"\xff\xfe\x00\x02" * 1_000_000), id="empty comments"),
        pytest.param(_with_header_parts(b"\xff" * 4_000_000), id="filler"),
        pytest.param(
            _with_header_parts(b"\xff\xfe\x00\x02" + b"\x00" * 4_000_000), id="garbage in header"
        ),
    ],
)
def test_unreadable_file_is_rejected(seller: TestClient, content: bytes) -> None:
    started = time.perf_counter()

    response = _upload(seller, content)

    _assert_api_error(response, 400, "PHOTOS_FILE_UNREADABLE")
    assert query("SELECT id FROM photos") == []
    # Ловушка отсеивается сразу, а не после секунд разбора
    assert time.perf_counter() - started < 2


# Настоящие заголовки богаче: части EXIF и профиля, заполнитель между ними
def test_rich_header_is_accepted(seller: TestClient) -> None:
    comment = b"\xff\xfe" + (60_000).to_bytes(2, "big") + b"x" * 59_998
    content = _with_header_parts((comment + b"\xff" * 3) * 20)

    assert _upload(seller, content).status_code == 201


def test_request_without_file_is_rejected(seller: TestClient) -> None:
    headers = {"X-CSRF-Token": csrf_token_from(seller, "/account/settings")}

    no_field = seller.post(UPLOAD_PATH, files={"other": ("a.jpg", jpeg(600, 600))}, headers=headers)
    text_field = seller.post(UPLOAD_PATH, data={"file": "text"}, headers=headers)
    two_files = seller.post(
        UPLOAD_PATH,
        files=[("file", ("a.jpg", b"1")), ("file", ("b.jpg", b"2"))],
        headers=headers,
    )

    _assert_api_error(no_field, 400, "PHOTOS_FILE_UNREADABLE")
    _assert_api_error(text_field, 400, "PHOTOS_FILE_UNREADABLE")
    _assert_api_error(two_files, 400, "BAD_REQUEST")


def test_big_file_is_rejected(seller: TestClient) -> None:
    content = jpeg(600, 600)
    content += b"\x00" * (5 * 1024 * 1024 + 1 - len(content))

    response = _upload(seller, content)

    assert _assert_api_error(response, 413, "PHOTOS_FILE_TOO_LARGE") == {
        "max_megabytes": 5,
        "max_megapixels": 8,
    }


# «Картинка-бомба»: файл маленький, а при распаковке занял бы сотни мегабайт.
# Размер читается из заголовка, до распаковки дело не доходит
def test_picture_bomb_is_rejected_before_decoding(
    seller: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    buffer = io.BytesIO()
    Image.new("L", (8000, 8000), 200).save(buffer, "JPEG", quality=10, optimize=True)
    bomb = buffer.getvalue()
    assert len(bomb) < 1024 * 1024

    def fail(*args: object) -> None:
        raise AssertionError("до распаковки дойти не должно")

    monkeypatch.setattr(photo_intake, "make_webp_copies", fail)

    _assert_api_error(_upload(seller, bomb), 413, "PHOTOS_FILE_TOO_LARGE")


# Кому можно


def test_guest_gets_error_instead_of_login_page(client: TestClient) -> None:
    response = client.post(
        UPLOAD_PATH, files={"file": ("a.jpg", jpeg(600, 600))}, follow_redirects=False
    )

    _assert_api_error(response, 401, "AUTH_LOGIN_REQUIRED")


def test_buyer_cannot_upload(client: TestClient) -> None:
    register(client, role="buyer")

    _assert_api_error(_upload(client, jpeg(600, 600)), 403, "AUTH_ROLE_NOT_ALLOWED")


def test_blocked_seller_cannot_upload(seller: TestClient) -> None:
    token = csrf_token_from(seller, "/account/settings")
    query("UPDATE users SET status = 'blocked'")

    response = _upload(seller, jpeg(600, 600), **{"X-CSRF-Token": token})

    _assert_api_error(response, 403, "AUTH_ACCOUNT_BLOCKED")


@pytest.mark.parametrize("token", ["", "wrong"])
def test_csrf_token_is_checked_before_reading_file(
    seller: TestClient, monkeypatch: pytest.MonkeyPatch, token: str
) -> None:
    async def fail(*args: object) -> None:
        raise AssertionError("файл читать не должны")

    monkeypatch.setattr("app.modules.seller_app.features.upload_photo.api.upload_photo", fail)

    response = _upload(seller, jpeg(600, 600), **{"X-CSRF-Token": token})

    _assert_api_error(response, 403, "CSRF_TOKEN_INVALID")


def test_other_site_cannot_upload(seller: TestClient) -> None:
    response = _upload(seller, jpeg(600, 600), Origin="https://evil.example")

    _assert_api_error(response, 403, "CSRF_TOKEN_INVALID")


def test_email_must_be_confirmed(client: TestClient) -> None:
    register(client)

    _assert_api_error(_upload(client, jpeg(600, 600)), 403, "SELLER_EMAIL_NOT_CONFIRMED")
    assert query("SELECT id FROM photos") == []


def test_daily_limit(seller: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(upload_service.PHOTO_UPLOADS_PER_SELLER, "max_attempts", 1)

    assert _upload(seller, jpeg(600, 600)).status_code == 201
    response = _upload(seller, jpeg(600, 600))

    params = _assert_api_error(response, 429, "PHOTOS_UPLOAD_LIMIT_REACHED")
    assert 0 < params["retry_after_seconds"] <= 24 * 60 * 60
    assert response.headers["retry-after"] == str(params["retry_after_seconds"])


# Сбои и нагрузка


def test_failed_copy_rolls_back_whole_upload(
    seller: TestClient, caplog: pytest.LogCaptureFixture,
) -> None:
    # Настоящий сбой второй записи в тестовой БД после успешной вставки Photo.
    query("ALTER TABLE temporary_photo_files ADD CONSTRAINT refuse_medium CHECK (size <> 'medium')")
    try:
        response = _upload(seller, jpeg(600, 600))
    finally:
        query("ALTER TABLE temporary_photo_files DROP CONSTRAINT refuse_medium")

    _assert_api_error(response, 503, "PHOTOS_TEMPORARILY_UNAVAILABLE")
    assert response.json()["error"]["request_id"] in caplog.text
    assert "refuse_medium" not in caplog.text
    assert "RIFF" not in caplog.text
    assert not query("SELECT id FROM photos")
    assert not query("SELECT photo_id FROM temporary_photo_files")
    assert _upload(seller, jpeg(600, 600)).status_code == 201


def test_pausing_temporary_uploads_preserves_accepted_photos(
    seller: TestClient, monkeypatch: pytest.MonkeyPatch,
) -> None:
    original = _upload(seller, jpeg(600, 600)).json()
    files = _photo_files(original["id"])
    monkeypatch.setattr(settings, "TEMPORARY_PHOTO_LIMIT_MIB", 0)
    monkeypatch.setattr(upload_service, "prepare_photo", lambda *_: pytest.fail("Загрузка приостановлена"))
    _assert_api_error(_upload(seller, jpeg(600, 600)), 503, "PHOTOS_TEMPORARILY_UNAVAILABLE")
    assert len(query("SELECT id FROM photos")) == 1
    assert seller.get(original["large_url"]).content == files["large.webp"]


def test_missing_temporary_size_does_not_fall_back_to_an_old_key(seller: TestClient) -> None:
    photo = _upload(seller, jpeg(600, 600)).json()
    get_file_storage().save(f"photos/{photo['id']}/medium.webp", b"old", "image/webp")
    query("DELETE FROM temporary_photo_files WHERE size='medium'")
    assert seller.get(photo["medium_url"]).status_code == 404
    assert seller.get(photo["small_url"]).status_code == 200
    query("DELETE FROM temporary_photo_files")
    assert seller.head(photo["medium_url"]).status_code == 404


def test_busy_server_asks_to_repeat(seller: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(images, "_processing_slots", asyncio.Semaphore(0))
    monkeypatch.setattr(images, "SLOT_WAIT_SECONDS", 0.05)

    response = _upload(seller, jpeg(600, 600))

    _assert_api_error(response, 503, "PHOTOS_TEMPORARILY_UNAVAILABLE")
    assert query("SELECT id FROM photos") == []


# Место в очереди освобождается и после ошибки: иначе через несколько битых
# файлов загрузка встала бы для всех
def test_slot_is_released_after_error(seller: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(images, "_processing_slots", asyncio.Semaphore(1))
    monkeypatch.setattr(images, "SLOT_WAIT_SECONDS", 0.5)

    for _ in range(3):
        _assert_api_error(_upload(seller, b"not a photo"), 400, "PHOTOS_FILE_UNREADABLE")

    assert _upload(seller, jpeg(600, 600)).status_code == 201


# Пока файл читается и обрабатывается, подключение к базе свободно: десять
# загрузок не остановят сайт
def test_database_connection_is_free_while_photo_is_processed(
    seller: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    connections_in_use: list[int] = []
    prepare_photo = upload_service.prepare_photo

    async def prepare_and_count(content: bytes):
        connections_in_use.append(engine.pool.checkedout())
        return await prepare_photo(content)

    monkeypatch.setattr(upload_service, "prepare_photo", prepare_and_count)

    assert _upload(seller, jpeg(600, 600)).status_code == 201
    assert connections_in_use == [0]


# API в целом: любая ошибка под /api/ — JSON


def test_unknown_api_address_and_method(client: TestClient) -> None:
    _assert_api_error(client.get("/api/nothing"), 404, "NOT_FOUND")
    wrong_method = client.get(UPLOAD_PATH)
    _assert_api_error(wrong_method, 405, "METHOD_NOT_ALLOWED")
    assert wrong_method.headers["allow"] == "POST"


def test_unexpected_error_hides_details(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fail(*args: object) -> None:
        raise RuntimeError("secret detail")

    monkeypatch.setattr("app.modules.seller_app.features.upload_photo.api.upload_photo", fail)
    with TestClient(app, base_url="https://testserver", raise_server_exceptions=False) as client:
        register(client)
        confirm_email()
        response = _upload(client, jpeg(600, 600))

    assert _assert_api_error(response, 500, "INTERNAL_SERVER_ERROR") == {}
    assert "secret" not in response.text


def test_huge_request_is_refused(seller: TestClient) -> None:
    huge = b"\x00" * (MAX_REQUEST_BYTES + 1)

    _assert_api_error(_upload(seller, huge), 413, "CONTENT_TOO_LARGE")

    # Без объявленной длины (по частям) предел срабатывает при чтении
    def parts():
        yield b'--b\r\nContent-Disposition: form-data; name="file"; filename="a.jpg"\r\n\r\n'
        for _ in range(MAX_REQUEST_BYTES // 65536 + 1):
            yield b"\x00" * 65536

    streamed = seller.post(
        UPLOAD_PATH,
        content=parts(),
        headers={
            "Content-Type": "multipart/form-data; boundary=b",
            "X-CSRF-Token": csrf_token_from(seller, "/account/settings"),
        },
    )
    _assert_api_error(streamed, 413, "CONTENT_TOO_LARGE")

    # У обычных форм предел тот же, ответ — обычный
    page = seller.post("/account/points/new", data={"name": "я" * MAX_REQUEST_BYTES})
    assert page.status_code == 413
    assert query("SELECT id FROM photos") == []


def test_media_folder_is_not_listed(client: TestClient) -> None:
    assert client.get("/media/").status_code == 404
    assert client.get("/media/photos/").status_code == 404
    assert Path(MEDIA_DIR).is_dir()
