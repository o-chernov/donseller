"""Прямые ссылки выдаются по источнику конкретного файла, включая смешанные формы."""

import uuid

import httpx2
from conftest import add_product, log_out, parse_page, product_id_from, query, sign_in_as
from direct_photos import build_shop
from direct_photos import direct_storage as direct_storage  # noqa: PLC0414 — фикстура pytest
from test_file_storage import BUCKET
from test_file_storage import cloud as cloud  # noqa: PLC0414 — фикстура pytest
from test_moderation import _admin_signs_in, _approve_product, _seller_signs_in
from test_photo_cleanup import NOW, TWO_WEEKS, _clean_up, _set_unused_since
from test_photo_publication import _publish, _upload, _withdraw

from app.core.settings import settings


def _og_image(html: str) -> str:
    return next(meta["content"] for meta in parse_page(html).metas if meta.get("property") == "og:image")


def test_ready_urls_preview_forms_and_protected_redirects(client, direct_storage) -> None:
    shop = build_shop(client, direct_storage)
    url = settings.PUBLIC_MEDIA_URL + "/published/photos"
    direct_storage.requests.clear()
    public = client.get("/" + shop.slug)
    assert public.status_code == 200 and "Выбор недели" in public.text
    for photo in (shop.photo, shop.avatar, shop.banner, shop.gallery):
        assert f"{url}/{photo}/" in public.text
    assert _og_image(public.text) in (f"{url}/{shop.gallery}/large.webp", f"{url}/{shop.avatar}/large.webp")
    product = client.get(shop.page)
    assert _og_image(product.text) == f"{url}/{shop.photo}/large.webp"
    for page in (public, product):
        assert "/media/public/" not in page.text and "/account/media/" not in page.text
        assert "test-key-id" not in page.text and "test-secret" not in page.text
    key = f"photos/{shop.photo}/medium.webp"
    for method in ("GET", "HEAD"):
        response = client.request(method, f"/media/public/{key}", follow_redirects=False)
        assert response.status_code == 307 and response.headers["location"] == f"{url}/{shop.photo}/medium.webp"
        assert response.headers["cache-control"] == "private, no-store"
        assert client.request(method, f"/account/media/{key}", follow_redirects=False).status_code == 404

    _seller_signs_in(client)
    for path, photo in (
        ("", shop.photo), ("/edit", shop.avatar), ("/edit", shop.gallery),
        (f"/products/{shop.product}/edit", shop.photo), ("/banner", shop.banner), ("/preview", shop.photo),
    ):
        page = client.get(shop.account + path)
        assert page.status_code == 200 and f"{url}/{photo}/" in page.text, path
    assert client.get(f"/account/media/{key}", follow_redirects=False).status_code == 307

    pending = _upload(client)
    response = add_product(client, shop.point, photo_ids=[shop.photo, pending], name="")
    assert f"{url}/{shop.photo}/medium.webp" in response.text
    assert f"/account/media/photos/{pending}/medium.webp" in response.text
    assert f"{url}/{pending}" not in response.text
    assert client.get(f"/account/media/photos/{pending}/medium.webp").status_code == 200
    assert client.get(f"/media/public/photos/{pending}/medium.webp").status_code == 404
    assert not direct_storage.requests

    log_out(client)
    sign_in_as(client, "seller", "other@example.com")
    assert client.get(f"/account/media/{key}", follow_redirects=False).status_code == 404
    assert client.get(f"/account/media/photos/{pending}/medium.webp").status_code == 404


def test_reuse_hide_withdraw_and_unknown_keys(client, direct_storage) -> None:
    shop = build_shop(client, direct_storage)
    _seller_signs_in(client)
    same = product_id_from(add_product(client, shop.point, photo_ids=[shop.photo]))
    _admin_signs_in(client)
    assert _approve_product(client, same).status_code == 303
    _publish(shop.photo)
    assert len([r for r in direct_storage.requests if r.method == "PUT"]) == 12
    query("UPDATE products SET is_hidden=true")
    key = f"photos/{shop.photo}/medium.webp"
    assert client.get(shop.page).status_code == 404
    assert client.get(f"/media/public/{key}", follow_redirects=False).status_code == 404
    assert "Выбор недели" not in client.get("/" + shop.slug).text
    base = f"{direct_storage.url}/{BUCKET}"
    old = f"/{BUCKET}/{key}"
    unknown = f"/{BUCKET}/photos/{uuid.uuid4()}/small.webp"
    direct_storage.objects[old] = direct_storage.objects[unknown] = b"private"
    with httpx2.Client(trust_env=False) as browser:
        for path in (old, unknown):
            assert browser.get(direct_storage.url + path).status_code == 403
            assert browser.head(direct_storage.url + path).status_code == 403
        assert browser.get(f"{base}/published/{key}").status_code == 200
        assert browser.head(f"{base}/published/{key}").status_code == 200
        assert "photo_withdrawn" in _withdraw(client, shop.photo).headers["location"]
        query("UPDATE products SET is_hidden=false")
        assert client.get(shop.page).status_code == 404
        assert client.get(f"/{shop.slug}/products/{same}").status_code == 404
        _publish(shop.photo)
        assert old not in direct_storage.objects and unknown in direct_storage.objects
        for size in ("small", "medium", "large"):
            url = f"{base}/published/photos/{shop.photo}/{size}.webp"
            assert browser.get(url).status_code == browser.head(url).status_code == 404


def test_cleanup_after_last_reference_and_rollback_of_delivery_mode(client, direct_storage, monkeypatch) -> None:
    shop = build_shop(client, direct_storage)
    key = f"photos/{shop.photo}/small.webp"
    with monkeypatch.context() as closed:
        closed.setattr(settings, "PUBLIC_MEDIA_URL", None)
        direct_storage.public_paths.clear()
        assert "/media/public/photos/" in client.get(shop.page).text
        assert client.get(f"/media/public/{key}").content == direct_storage.objects[f"/{BUCKET}/published/{key}"]
        assert "authorization" in direct_storage.requests[-1].headers
    direct_storage.public_paths.update(direct_storage.objects)
    _set_unused_since(shop.photo, NOW - 2 * TWO_WEEKS)
    _clean_up()
    assert f"/{BUCKET}/published/{key}" in direct_storage.objects
    query("DELETE FROM products WHERE id=:id", id=uuid.UUID(shop.product))
    _set_unused_since(shop.photo, NOW - 2 * TWO_WEEKS)
    _clean_up()
    assert all(shop.photo not in path for path in direct_storage.objects)
    assert any(shop.gallery in path for path in direct_storage.objects)
