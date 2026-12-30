"""Витрина с загруженными через сайт снимками и локальным HTTP-имитатором S3."""

from dataclasses import dataclass
from datetime import datetime

import pytest
from conftest import (
    add_product,
    confirm_email,
    create_trade_point,
    product_id_from,
    query,
    register,
    trade_point_id_from,
    trade_point_slug,
)
from test_file_storage import BUCKET, FakeCloud
from test_moderation import (
    _admin_signs_in,
    _approve_product,
    _approve_trade_point,
    _requested_at,
    _seller_signs_in,
)
from test_photo_publication import _publish, _upload
from test_public_storefront import _post

from app.core.file_storage import get_file_storage
from app.core.local_time import DISPLAY_TIMEZONE
from app.core.settings import settings


@pytest.fixture
def direct_storage(cloud: FakeCloud, monkeypatch):
    cloud.objects = {}
    monkeypatch.setattr(settings, "FILE_STORAGE", "s3")
    # Только в тестах вместо внешнего HTTPS-домена используется localhost.
    # Хост отличается от 127.0.0.1, где открывается сайт в браузере.
    monkeypatch.setattr(settings, "PUBLIC_MEDIA_URL", f"{cloud.url.replace('127.0.0.1', 'localhost')}/{BUCKET}")
    get_file_storage.cache_clear()
    try:
        yield cloud
    finally:
        get_file_storage.cache_clear()


@dataclass(frozen=True)
class Shop:
    point: str
    slug: str
    gallery: str
    avatar: str
    product: str
    photo: str
    banner: str

    @property
    def account(self):
        return f"/account/points/{self.point}"

    @property
    def page(self):
        return f"/{self.slug}/products/{self.product}"


def build_shop(client, cloud: FakeCloud) -> Shop:
    register(client)
    confirm_email()
    gallery, avatar = _upload(client), _upload(client)
    point = trade_point_id_from(create_trade_point(client, photo_ids=[gallery], avatar_photo_id=avatar))
    _admin_signs_in(client)
    assert _approve_trade_point(client, point).status_code == 303
    assert not cloud.requests
    _publish(gallery)
    _publish(avatar)

    _seller_signs_in(client)
    photo = _upload(client)
    product = product_id_from(add_product(client, point, photo_ids=[photo]))
    _admin_signs_in(client)
    assert _approve_product(client, product).status_code == 303
    _publish(photo)

    _seller_signs_in(client)
    banner = _upload(client)
    today = datetime.now(DISPLAY_TIMEZONE).date().isoformat()
    response = _post(client, f"/account/points/{point}/banner", title="Выбор недели", photo_ids=banner,
                     first_day=today, last_day=today, target="product:" + product)
    assert response.status_code == 303
    _admin_signs_in(client)
    banner_id = str(query("SELECT id FROM storefront_banners")[0]["id"])
    version = _requested_at("storefront_banners", banner_id)
    assert _post(client, f"/account/moderation/banners/{banner_id}/approve", requested_at=version).status_code == 303
    _publish(banner)
    assert len(cloud.objects) == 12
    assert all(key.startswith(f"/{BUCKET}/published/photos/") for key in cloud.objects)
    assert all(r.headers["cache-control"] == "public, max-age=0, must-revalidate"
               for r in cloud.requests if r.method == "PUT")
    cloud.public_paths.update(cloud.objects)
    return Shop(point, trade_point_slug(point), gallery, avatar, product, photo, banner)
