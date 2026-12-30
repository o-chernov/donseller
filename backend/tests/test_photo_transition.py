"""Репетиция перехода со старого пути в том же хранилище."""

import asyncio
import subprocess
import sys
import uuid

import pytest
from conftest import (
    add_product,
    confirm_email,
    create_trade_point,
    new_photo_id,
    product_id_from,
    query,
    register,
    seller_with_approved_trade_point,
    trade_point_id_from,
    trade_point_slug,
)
from photo_files import jpeg
from test_moderation import _admin_signs_in, _approve_product, _approve_trade_point
from test_photo_publication import _publish, _temporary, _withdraw

from app.core.file_storage import get_file_storage
from app.core.settings import settings
from app.modules.catalog.features.prepare_photo_storage.service import (
    TransferAction,
    TransferResult,
    prepare_photo_storage,
)
from app.modules.photos.domain.photo_intake import prepare_photo


def _legacy_photo() -> str:
    photo = new_photo_id()
    prepared = asyncio.run(prepare_photo(jpeg(600, 600)))
    for size, copy in prepared.copies.items():
        get_file_storage().save(f"photos/{photo}/{size}.webp", copy.content, "image/webp")
    return photo


def _transfer(photo: str, action: str) -> TransferResult:
    return asyncio.run(prepare_photo_storage(get_file_storage(), uuid.UUID(photo), TransferAction(action)))


def test_old_gallery_and_avatar_transfer_and_switch_back_without_loss(client, monkeypatch) -> None:
    register(client)
    confirm_email()
    gallery, avatar = _legacy_photo(), _legacy_photo()
    query("UPDATE photos SET file_source='storage' WHERE id=:id", id=uuid.UUID(avatar))
    point = trade_point_id_from(create_trade_point(client, photo_ids=[gallery], avatar_photo_id=avatar))
    _admin_signs_in(client)
    assert _approve_trade_point(client, point).status_code == 303
    path = "/" + trade_point_slug(point)
    old = f"photos/{gallery}/medium.webp"
    original = get_file_storage().read(old, 1_000_000)
    assert client.get("/media/public/" + old).content == original
    with monkeypatch.context() as direct:
        direct.setattr(settings, "PUBLIC_MEDIA_URL", "https://cdn.example.org")
        assert client.get(path).status_code == 404
        assert _transfer(gallery, "stage") == TransferResult.BLOCKED

    for photo in (gallery, avatar):
        assert _transfer(photo, "audit") == TransferResult.APPROVED
        assert not _temporary(photo)
        assert _transfer(photo, "stage") == TransferResult.APPROVED
        assert _transfer(photo, "stage") == TransferResult.BUSY
        assert _temporary(photo) == 3
        assert _transfer(photo, "verify") == TransferResult.BUSY
    assert client.get(path).status_code == 404
    for photo in (gallery, avatar):
        _publish(photo)
        assert _temporary(photo) == 0
        assert _transfer(photo, "verify") == TransferResult.VERIFIED
        assert _transfer(photo, "stage") == TransferResult.BLOCKED
    assert get_file_storage().read(old, 1_000_000) == original
    with monkeypatch.context() as direct:
        direct.setattr(settings, "PUBLIC_MEDIA_URL", "https://cdn.example.org")
        assert "https://cdn.example.org/published/" in client.get(path).text
    # Для отката выдачи не требуется восстановление старых публичных прав.
    assert client.get("/media/public/" + old).content == original
    get_file_storage().save("published/" + old, b"wrong bytes", "image/webp")
    assert _transfer(gallery, "verify") == TransferResult.MISMATCH


def test_unknown_missing_withdrawn_and_corrupt_are_never_transferred(client, monkeypatch) -> None:
    register(client)
    confirm_email()
    photo = _legacy_photo()
    assert _transfer(str(uuid.uuid4()), "stage") == TransferResult.BLOCKED
    with monkeypatch.context() as limited:
        limited.setattr(settings, "TEMPORARY_PHOTO_LIMIT_MIB", 0)
        assert _transfer(photo, "stage") == TransferResult.NO_SPACE
    storage = get_file_storage()
    storage.save(f"photos/{photo}/medium.webp", b"not WebP", "image/webp")
    assert _transfer(photo, "stage") == TransferResult.INVALID
    storage.delete(f"photos/{photo}/small.webp")
    assert _transfer(photo, "stage") == TransferResult.INVALID
    _admin_signs_in(client)
    assert "photo_withdrawn" in _withdraw(client, photo).headers["location"]
    assert _transfer(photo, "stage") == TransferResult.BLOCKED
    _publish(photo)
    assert not query("SELECT photo_id FROM temporary_photo_files")


def test_no_decision_keeps_legacy_photo_private_and_cli_is_repeatable(client) -> None:
    register(client)
    confirm_email()
    photo = _legacy_photo()
    point = trade_point_id_from(create_trade_point(client, photo_ids=[photo]))
    query("UPDATE trade_points SET moderation_status='approved'")
    assert _transfer(photo, "audit") == TransferResult.PRIVATE
    assert not _temporary(photo)
    # Отдельный процесс, с окружением тестовой базы и локальной папки из conftest.
    for action, expected in (("stage", "private"), ("verify", "verified")):
        result = subprocess.run(
            [sys.executable, "-B", "-m", "app.modules.catalog.features.prepare_photo_storage.cli",
             action, photo, photo],
            check=True, capture_output=True, timeout=30,
        )
        assert result.stdout.decode().splitlines() == [f"{photo} {expected}"]
    assert not query("SELECT photo_id FROM photo_publications")
    assert _temporary(photo) == 3
    assert client.get(f"/account/media/photos/{photo}/small.webp").status_code == 200
    assert client.get("/" + trade_point_slug(point)).status_code == 404
    assert client.get(f"/media/public/photos/{photo}/small.webp").status_code == 404
    query("UPDATE temporary_photo_files SET content='changed' WHERE size='medium'")
    assert _transfer(photo, "verify") == TransferResult.MISMATCH


@pytest.mark.parametrize("reason", ["withdrawn", "removed", "later_rejection", "another_owner"])
def test_historical_approval_is_insufficient(client, reason) -> None:
    point = seller_with_approved_trade_point(client)
    photo = _legacy_photo()
    product = product_id_from(add_product(client, point, photo_ids=[photo]))
    _admin_signs_in(client)
    _approve_product(client, product)
    if reason == "withdrawn":
        _withdraw(client, photo)
        assert _transfer(photo, "audit") == TransferResult.BLOCKED
        return
    if reason == "removed":
        query("DELETE FROM product_photos WHERE product_id=:id", id=uuid.UUID(product))
    elif reason == "later_rejection":
        query("""
            INSERT INTO moderation_decisions
                (id, item_kind, item_id, seller_id, moderation_requested_at,
                 checked_content, verdict, moderator_kind, created_at)
            SELECT gen_random_uuid(), item_kind, item_id, seller_id, moderation_requested_at,
                   checked_content, 'rejected', moderator_kind, created_at + interval '1 minute'
            FROM moderation_decisions WHERE item_id=:id
        """, id=uuid.UUID(product))
    else:
        query("UPDATE photos SET uploaded_by=(SELECT id FROM users WHERE email='boss@example.com') "
              "WHERE id=:id", id=uuid.UUID(photo))
    assert _transfer(photo, "stage") == TransferResult.PRIVATE
    assert _temporary(photo) == 3
    assert not query("SELECT photo_id FROM photo_publications")
    assert _transfer(photo, "verify") == TransferResult.VERIFIED


def test_transfer_rechecks_withdrawal_after_reading_without_database_lock(client, monkeypatch) -> None:
    register(client)
    confirm_email()
    photo = _legacy_photo()
    _admin_signs_in(client)
    storage = get_file_storage()
    read = storage.read

    def withdraw_while_reading(key, limit):
        monkeypatch.setattr(storage, "read", read)
        assert "photo_withdrawn" in _withdraw(client, photo).headers["location"]
        return read(key, limit)

    monkeypatch.setattr(storage, "read", withdraw_while_reading)
    assert _transfer(photo, "stage") == TransferResult.CHANGED
    assert not _temporary(photo)
