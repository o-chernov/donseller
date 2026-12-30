"""Показ помощника и подписанное действие в форме нового товара."""

import re
import uuid
from dataclasses import replace

import pytest
from conftest import (
    add_product,
    csrf_token_from,
    new_photo_id,
    product_id_from,
    query,
    seller_with_approved_trade_point,
    set_trade_point_status,
)
from fastapi.testclient import TestClient

from app.main import app
from app.modules.product_by_photo.dependencies import available_models
from app.modules.product_by_photo.domain.settings import DescriptionModelKey


def _ready(monkeypatch: pytest.MonkeyPatch) -> None:
    ready = replace(available_models(), ready=frozenset({DescriptionModelKey.PRIMARY}))
    monkeypatch.setitem(app.dependency_overrides, available_models, lambda: ready)
    query("UPDATE product_assistance_settings SET enabled=true, fills=5, descriptions=5")
    query("UPDATE product_assistance_policies SET daily_fill_limit=3")


def _manual(html: str) -> None:
    assert 'id="name"' in html and 'id="category_id"' in html and 'id="description"' in html
    assert "data-product-by-photo" not in html
    assert "product-by-photo.js" not in html and "product-by-photo.css" not in html
    assert "data-action-token" not in html


def test_voice_hint_and_single_pro_attachment_benefit(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    point = seller_with_approved_trade_point(client)
    _ready(monkeypatch)
    ready = replace(available_models(), ready=frozenset({DescriptionModelKey.PRIMARY}), transcription_available=True)
    monkeypatch.setitem(app.dependency_overrides, available_models, lambda: ready)
    query("UPDATE product_assistance_settings SET transcriptions=5")
    query("UPDATE product_assistance_policies SET voice_allowed=true, max_photos=1")
    path = f"/account/points/{point}/products/new"
    html = client.get(path).text
    assert 'aria-describedby="voice-hint assistant-recipient"' in html
    assert 'id="assistant-recipient" data-recipient-label' in html
    assert "Не называйте имена, контакты, адреса и данные документов" in html
    details = html.split("data-benefits", 1)[1].split("</details>", 1)[0]
    assert "до 2 фото с голосом" in details.split("</summary>")[0]
    assert "приложить до 2 фото" in details.split("</summary>")[1]
    query("UPDATE product_assistance_policies SET max_photos_with_voice=1")
    assert "data-benefits" not in client.get(path).text


def test_only_new_products_in_an_eligible_point_receive_actions(
    client: TestClient, monkeypatch: pytest.MonkeyPatch,
) -> None:
    point = seller_with_approved_trade_point(client)
    path = f"/account/points/{point}/products"
    query("UPDATE product_assistance_settings SET enabled=true")
    _manual(client.get(path + "/new").text)  # Сборка закрыта даже при изменении строки в БД.
    _ready(monkeypatch)
    product = product_id_from(add_product(client, point))
    _manual(client.get(f"{path}/{product}/edit").text)
    query("UPDATE product_assistance_settings SET enabled=false")
    _manual(client.get(path + "/new").text)
    query("UPDATE product_assistance_settings SET enabled=true")
    query("UPDATE product_assistance_policies SET photo_allowed=false, voice_allowed=true")
    _manual(client.get(path + "/new").text)
    query("UPDATE product_assistance_policies SET photo_allowed=true")
    query("UPDATE users SET is_email_verified=false")
    _manual(client.get(path + "/new").text)
    query("UPDATE users SET is_email_verified=true")
    set_trade_point_status(point, "pending")
    html = client.get(path + "/new").text
    assert "Точка ещё на проверке" in html and "data-action-token" not in html


def test_form_action_works_and_never_promises_a_mode_missing_from_the_worker(
    client: TestClient, monkeypatch: pytest.MonkeyPatch,
) -> None:
    point = seller_with_approved_trade_point(client)
    _ready(monkeypatch)
    path = f"/account/points/{point}/products/new"
    response = client.get(path)
    assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
    html = response.text
    assert html.index("data-photo-list") < html.index("data-product-by-photo") < html.index('id="name"')
    assert "product-by-photo.js" in html and "product-by-photo.css" in html
    assert 'data-limit="1"' in html and 'data-remaining="3"' in html
    assert "data-benefits" in html and "до 5 фото" in html and "product-voice.js" not in html
    assert "объяснение голосом" not in html
    assert "data-product-voice" not in html and "data-voice-start" not in html
    assert "Объяснить голосом" not in html
    assert not query("SELECT * FROM product_assistance_jobs")
    token = re.search('data-action-token="([^"]+)"', html)[1]
    fields = {
        "action_token": token, "request_key": str(uuid.uuid4()),
        "settings_version": "1", "photo_ids": new_photo_id(),
    }
    receipt = client.post(
        f"/api/points/{point}/product-by-photo/suggestions",
        headers={"X-CSRF-Token": csrf_token_from(client, path)},
        files={key: (None, value) for key, value in fields.items()},
    )
    assert receipt.status_code == 202
    assert receipt.json()["access"]["remaining_fills"] == 2
    assert 'data-remaining="2"' in client.get(path).text
    assert not query("SELECT * FROM products")


def test_equal_limits_hide_pro_and_allow_multiple_photos_on_free(
    client: TestClient, monkeypatch: pytest.MonkeyPatch,
) -> None:
    point = seller_with_approved_trade_point(client)
    _ready(monkeypatch)
    query("UPDATE product_assistance_policies SET max_photos=3")
    response = client.get(f"/account/points/{point}/products/new")
    assert 'data-limit="3"' in response.text and 'data-max-count="5"' in response.text
    assert "data-benefits" not in response.text


def test_manual_validation_preserves_fields_and_renews_form_action(
    client: TestClient, monkeypatch: pytest.MonkeyPatch,
) -> None:
    point = seller_with_approved_trade_point(client)
    _ready(monkeypatch)
    photo = new_photo_id()
    response = add_product(client, point, name="Моя лампа", price="?", photo_ids=[photo])
    assert response.status_code == 400
    assert 'value="Моя лампа"' in response.text and photo in response.text
    assert "data-action-token" in response.text
    assert not query("SELECT * FROM product_assistance_jobs")
    assert not query("SELECT * FROM products")
