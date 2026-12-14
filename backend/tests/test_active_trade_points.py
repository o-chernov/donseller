import asyncio
import uuid

import pytest
from fastapi.testclient import TestClient

from app.core.database import worker_session
from app.modules.catalog.domain.active_trade_point import active_directions
from campaign_steps import (
    add_approved_products,
    approved_seller,
    set_activity_threshold,
    set_city_stage,
    sign_in_admin,
    sign_in_seller,
)
from conftest import add_product, category_id, csrf_token_from, query

# Активная точка: одобрена, допущена (продавец не заблокирован, город
# подключён) и набрала порог одобренных товаров с фото хотя бы в одном
# своём направлении. Порог меняют в разделе админа «Каталог»


# Активные точки и направления: {id точки: {названия направлений}}
def _active() -> dict[str, set[str]]:
    async def run() -> list:
        async with worker_session() as session:
            return list(await session.execute(active_directions()))

    names = {row["id"]: row["name"] for row in query("SELECT id, name FROM product_categories")}
    active: dict[str, set[str]] = {}
    for trade_point_id, category in asyncio.run(run()):
        active.setdefault(str(trade_point_id), set()).add(names[category])
    return active


def _set_product(product_id: str, **columns: object) -> None:
    for column, value in columns.items():
        query(
            f"UPDATE products SET {column} = :value WHERE id = :id",
            value=value,
            id=uuid.UUID(product_id),
        )


def test_point_with_enough_products_is_active(client: TestClient) -> None:
    set_activity_threshold(2)
    trade_point_id = approved_seller(client, "ivan@example.com", 1)
    add_approved_products(client, trade_point_id, 1)
    assert _active() == {}

    add_approved_products(client, trade_point_id, 1)

    assert _active() == {trade_point_id: {"Сантехника"}}


# Не считаются: на проверке, отклонённый, скрытый, без фото и товар
# не из направлений точки
@pytest.mark.parametrize(
    "spoil",
    [
        {"moderation_status": "pending"},
        {"moderation_status": "rejected"},
        {"is_hidden": True},
        "no_photo",
        "other_category",
    ],
)
def test_only_approved_visible_products_with_photo_count(
    client: TestClient, spoil: dict[str, object] | str
) -> None:
    set_activity_threshold(2)
    trade_point_id = approved_seller(client, "ivan@example.com", 1)
    product_id, _ = add_approved_products(client, trade_point_id, 2)
    assert trade_point_id in _active()

    if spoil == "no_photo":
        query("DELETE FROM product_photos WHERE product_id = :id", id=uuid.UUID(product_id))
    elif spoil == "other_category":
        _set_product(product_id, category_id=uuid.UUID(category_id("Мебель")))
    else:
        assert isinstance(spoil, dict)
        _set_product(product_id, **spoil)

    assert _active() == {}


# Точка на проверке, отклонённая, точка заблокированного продавца и точка
# в городе из «Скоро» не активны, даже с товарами
@pytest.mark.parametrize("state", ["pending", "rejected", "blocked", "city_soon"])
def test_point_must_be_approved_and_allowed(client: TestClient, state: str) -> None:
    set_activity_threshold(1)
    trade_point_id = approved_seller(client, "ivan@example.com", 1)
    add_approved_products(client, trade_point_id, 1)
    assert trade_point_id in _active()

    if state == "blocked":
        query("UPDATE users SET status = 'blocked'")
    elif state == "city_soon":
        set_city_stage("soon")
    else:
        query("UPDATE trade_points SET moderation_status = :state", state=state)

    assert _active() == {}


# Порог считается в каждом направлении отдельно: товары двух направлений
# не складываются
def test_threshold_is_per_direction(client: TestClient) -> None:
    set_activity_threshold(2)
    trade_point_id = approved_seller(
        client, "ivan@example.com", 1, categories=("Сантехника", "Мебель")
    )
    add_approved_products(client, trade_point_id, 1, "Сантехника")
    add_approved_products(client, trade_point_id, 1, "Мебель")
    assert _active() == {}

    add_approved_products(client, trade_point_id, 1, "Мебель")

    assert _active() == {trade_point_id: {"Мебель"}}


def test_cabinet_shows_progress_to_catalog(client: TestClient) -> None:
    set_activity_threshold(2)
    trade_point_id = approved_seller(client, "ivan@example.com", 1)
    add_approved_products(client, trade_point_id, 1)
    # Товар на проверке не считается
    add_product(client, trade_point_id)

    html = client.get(f"/account/points/{trade_point_id}").text
    assert "До каталога" in html
    assert "1 из 2" in html
    assert "Точка станет активной" in html

    add_approved_products(client, trade_point_id, 1)
    html = client.get(f"/account/points/{trade_point_id}").text
    assert "2 из 2" in html
    assert "Точка активна" in html


# На проверке — блока нет: сначала одобрение
def test_pending_point_has_no_progress_block(client: TestClient) -> None:
    trade_point_id = approved_seller(client, "ivan@example.com", 1)
    query("UPDATE trade_points SET moderation_status = 'pending'")

    assert "До каталога" not in client.get(f"/account/points/{trade_point_id}").text


# Раздел «Каталог»: пороги по направлениям


def _thresholds_form(client: TestClient, **values: str) -> dict[str, str]:
    form = {"csrf_token": csrf_token_from(client, "/account/catalog")}
    for row in query("SELECT id, name FROM product_categories"):
        form[f"threshold_{row['id']}"] = values.get(row["name"], "5")
    return form


def _threshold(name: str) -> int:
    return query(
        "SELECT activity_threshold FROM product_categories WHERE name = :name", name=name
    )[0]["activity_threshold"]


def test_admin_changes_threshold_and_it_applies_at_once(client: TestClient) -> None:
    trade_point_id = approved_seller(client, "ivan@example.com", 1)
    add_approved_products(client, trade_point_id, 1)
    assert _active() == {}
    sign_in_admin(client)
    page = client.get("/account/catalog").text
    assert "Порог активной точки" in page

    response = client.post(
        "/account/catalog",
        data=_thresholds_form(client, Сантехника="1"),
        follow_redirects=False,
    )

    assert response.headers["location"] == "/account/catalog?notice=thresholds_saved"
    assert _threshold("Сантехника") == 1
    assert _threshold("Мебель") == 5
    assert trade_point_id in _active()
    sign_in_seller(client)
    assert "Точка активна" in client.get(f"/account/points/{trade_point_id}").text


@pytest.mark.parametrize("wrong", ["0", "101", "пять", "", "2.5"])
def test_wrong_threshold_is_rejected(client: TestClient, wrong: str) -> None:
    sign_in_admin(client)

    response = client.post(
        "/account/catalog", data=_thresholds_form(client, Мебель=wrong, Сантехника="3")
    )

    assert response.status_code == 400
    assert "Порог — целое число от 1 до 100. Проверьте: Мебель" in response.text
    # Введённое возвращается в форму, ничего не сохранено
    assert f'name="threshold_{category_id("Мебель")}"' in response.text
    assert _threshold("Сантехника") == 5
    assert _threshold("Мебель") == 5


# Подделанное поле с чужим id не ломает форму: читаются только направления
def test_unknown_threshold_field_is_ignored(client: TestClient) -> None:
    sign_in_admin(client)
    form = _thresholds_form(client)
    form[f"threshold_{uuid.uuid4()}"] = "7"

    response = client.post("/account/catalog", data=form, follow_redirects=False)

    assert response.status_code == 303
