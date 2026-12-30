"""Известный адрес сам по себе не даёт прав ни гостю, ни сотруднику."""

import threading
import uuid
from concurrent.futures import ThreadPoolExecutor

import pytest
from conftest import (
    add_product,
    new_photo_id,
    own_photo_id,
    product_id_from,
    query,
    seller_with_approved_trade_point,
    set_trade_point_status,
    sign_in_as,
)
from fastapi.testclient import TestClient

from app.core.database import engine
from app.core.file_storage import get_file_storage
from app.modules.photos.domain.photo import PhotoSize, photo_file_key


def _save_copy(photo: str) -> tuple[str, str]:
    key = photo_file_key(uuid.UUID(photo), PhotoSize.SMALL)
    get_file_storage().save(key, b"copy", "image/webp")
    return f"/media/public/{key}", f"/account/media/{key}"


def _closed(client: TestClient, url: str) -> None:
    for method in ("GET", "HEAD"):
        response = client.request(method, url, headers={"If-None-Match": "*", "Range": "bytes=0-1"})
        assert response.status_code == 404
        assert response.content == b""
        assert response.headers["cache-control"] == "private, no-store"
        assert "etag" not in response.headers


def test_access_follows_current_moderation_queue(client: TestClient) -> None:
    point = seller_with_approved_trade_point(client)
    photo = new_photo_id()
    public, private = _save_copy(photo)
    _, draft = _save_copy(new_photo_id())
    add_product(client, point, photo_ids=[photo])
    _closed(client, public)
    assert client.get(private).content == b"copy"
    assert client.head(private).headers["cross-origin-resource-policy"] == "same-origin"
    client.cookies.clear()
    sign_in_as(client, "seller", "other@example.com")
    _closed(client, private)
    client.cookies.clear()
    sign_in_as(client, "buyer", "buyer@example.com")
    _closed(client, private)
    _closed(client, public)
    client.cookies.clear()
    sign_in_as(client, "admin", "review@example.com")
    _closed(client, draft)
    _closed(client, public)
    assert client.get(private).content == b"copy"
    query("UPDATE products SET is_hidden=true")
    _closed(client, private)
    query("UPDATE products SET is_hidden=false")
    assert client.get(private).content == b"copy"
    query("UPDATE products SET moderation_status='rejected'")
    _closed(client, private)
    _closed(client, public)


def test_shared_photo_does_not_open_other_photos_of_pending_product(client: TestClient) -> None:
    """Одно фото уже на витрине точки. Второе есть только в заявке товара."""
    point = seller_with_approved_trade_point(client)
    gallery, new = own_photo_id(), new_photo_id()
    shared_public, shared_private = _save_copy(gallery)
    new_public, new_private = _save_copy(new)
    product_id_from(add_product(client, point, photo_ids=[gallery, new]))
    client.cookies.clear()
    assert client.get(shared_public).content == b"copy"
    _closed(client, new_public)
    sign_in_as(client, "admin", "review@example.com")
    assert client.get(shared_private).content == client.get(new_private).content == b"copy"
    _closed(client, new_public)
    # Точка больше не допущена. Из очереди уходят и она, и её товары.
    query("UPDATE cities SET stage='soon'")
    for path in (shared_public, shared_private, new_public, new_private):
        _closed(client, path)


def test_last_public_product_controls_access(client: TestClient) -> None:
    point = seller_with_approved_trade_point(client)
    photo = new_photo_id()
    public, private = _save_copy(photo)
    first = product_id_from(add_product(client, point, photo_ids=[photo]))
    product_id_from(add_product(client, point, photo_ids=[photo]))
    query("UPDATE products SET moderation_status='approved', availability='out_of_stock'")
    client.cookies.clear()
    _closed(client, private)
    response = client.get(public)
    assert response.content == b"copy"
    assert response.headers["cache-control"] == "private, no-store"
    assert client.head(public).headers["content-length"] == "4"
    query("UPDATE products SET is_hidden=true WHERE id=:id", id=uuid.UUID(first))
    assert client.get(public).content == b"copy"
    query("UPDATE products SET moderation_status='pending' WHERE is_hidden=false")
    _closed(client, public)
    query("UPDATE products SET is_hidden=false, moderation_status='approved'")
    set_trade_point_status(point, "pending")
    _closed(client, public)
    set_trade_point_status(point, "approved")
    assert client.get(public).content == b"copy"
    query("DELETE FROM products")
    _closed(client, public)


def test_avatar_and_gallery_follow_point_city_and_seller(client: TestClient) -> None:
    point = seller_with_approved_trade_point(client)
    avatar = new_photo_id()
    query("UPDATE trade_points SET avatar_photo_id=:id", id=uuid.UUID(avatar))
    photos = [_save_copy(own_photo_id()), _save_copy(avatar)]
    for public, private in photos:
        assert client.get(public).content == client.get(private).content == b"copy"
    query("UPDATE cities SET stage='soon'")
    for public, _ in photos:
        _closed(client, public)
    query("UPDATE cities SET stage='recruiting'")
    set_trade_point_status(point, "pending")
    for public, _ in photos:
        _closed(client, public)
    set_trade_point_status(point, "approved")
    query("UPDATE users SET status='blocked'")
    for public, private in photos:
        _closed(client, public)
        _closed(client, private)


def test_only_existing_copies_and_supported_sizes(client: TestClient) -> None:
    seller_with_approved_trade_point(client)
    public, private = _save_copy(own_photo_id())
    for path in (public, private):
        for size in ("original", "medium", "large"):
            _closed(client, path.replace("small", size))
        _closed(client, path.replace(own_photo_id(), "invalid-id"))


def test_parallel_gallery_releases_database_before_storage(
    client: TestClient, monkeypatch: pytest.MonkeyPatch,
) -> None:
    seller_with_approved_trade_point(client)
    public, _ = _save_copy(own_photo_id())
    client.cookies.clear()
    waiting = threading.Barrier(9, timeout=10)
    release = threading.Event()
    storage = get_file_storage()

    def read(key: str, limit: int) -> bytes:
        if not release.is_set():
            waiting.wait()
            assert release.wait(10)
        return b"copy"

    monkeypatch.setattr(storage, "read", read)
    with ThreadPoolExecutor(max_workers=8) as clients:
        batch = [clients.submit(client.get, public) for _ in range(8)]
        try:
            waiting.wait()
            assert engine.sync_engine.pool.checkedout() == 0
        finally:
            release.set()
        assert all(response.result().content == b"copy" for response in batch)
