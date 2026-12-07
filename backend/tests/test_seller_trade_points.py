import json
import uuid
from dataclasses import replace

import pytest
from fastapi.testclient import TestClient

from app.modules.tariffs.domain.tariff import TARIFF_LIMITS, Tariff
from conftest import (
    add_product,
    confirm_email,
    create_trade_point,
    csrf_token_from,
    log_out,
    make_admin,
    parse_page,
    query,
    register,
    seller_with_approved_trade_point,
    set_trade_point_status,
    sign_in_as,
    trade_point_form,
    trade_point_id_from,
    trade_point_slug,
)

# «Моя точка»: создание точки (подтверждённый email, предел тарифа), статус
# проверки, правка с повторной проверкой, удаление, доступ только к своему

SELLER_EMAIL = "ivan@example.com"
OTHER_SELLER_EMAIL = "olga@example.com"


# Точки из базы. JSONB в запросе без типов приходит строкой — разбираем сами
def _trade_points() -> list[dict]:
    rows = query(
        "SELECT id, seller_id, name, kind, address, moderation_status, moderation_requested_at,"
        " opening_hours::text AS opening_hours, payment_methods::text AS payment_methods"
        " FROM trade_points ORDER BY created_at"
    )
    return [
        {
            **row,
            "opening_hours": json.loads(row["opening_hours"]),
            "payment_methods": json.loads(row["payment_methods"]),
        }
        for row in rows
    ]


def _status(trade_point_id: str) -> str:
    return query(
        "SELECT moderation_status FROM trade_points WHERE id = :id", id=uuid.UUID(trade_point_id)
    )[0]["moderation_status"]


# Правка формой: ссылка — прежняя, если тест не меняет её сам
def _edit(client: TestClient, trade_point_id: str, **overrides: object):
    form = trade_point_form(**{"slug": trade_point_slug(trade_point_id), **overrides})
    form["csrf_token"] = csrf_token_from(client, "/account/settings")
    return client.post(
        f"/account/points/{trade_point_id}/edit", data=form, follow_redirects=False
    )


def _delete(client: TestClient, trade_point_id: str):
    return client.post(
        f"/account/points/{trade_point_id}/delete",
        data={"csrf_token": csrf_token_from(client, "/account/settings")},
        follow_redirects=False,
    )


@pytest.mark.parametrize(
    "path", ["/account/points", "/account/points/new", f"/account/points/{uuid.uuid4()}"]
)
def test_guest_is_sent_to_login(client: TestClient, path: str) -> None:
    response = client.get(path, follow_redirects=False)

    assert response.status_code == 303
    assert response.headers["location"] == "/login"


@pytest.mark.parametrize("role", ["buyer", "admin"])
def test_only_sellers_open_trade_points(client: TestClient, role: str) -> None:
    sign_in_as(client, role)

    for path in ("/account/points", "/account/points/new"):
        response = client.get(path, follow_redirects=False)
        assert response.status_code == 303
        assert response.headers["location"] == "/account"


def test_blocked_seller_sees_block_notice(client: TestClient) -> None:
    register(client)
    query("UPDATE users SET status = 'blocked' WHERE email = :email", email=SELLER_EMAIL)

    response = client.get("/account/points", follow_redirects=False)

    assert response.headers["location"] == "/account/blocked"


def test_seller_without_trade_point_is_invited_to_create_one(client: TestClient) -> None:
    register(client)

    response = client.get("/account/points", follow_redirects=False)

    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    assert "Откройте свою точку" in response.text
    assert "/account/points/new" in parse_page(response.text).links


def test_unconfirmed_email_cannot_open_trade_point(client: TestClient) -> None:
    register(client)

    page = client.get("/account/points/new")
    response = create_trade_point(client)

    assert "Сначала подтвердите email" in page.text
    assert 'action="/account/points/new"' not in page.text
    assert response.status_code == 403
    assert "Сначала подтвердите email" in response.text
    assert _trade_points() == []


def test_new_trade_point_waits_for_moderation(client: TestClient) -> None:
    register(client)
    confirm_email()

    response = create_trade_point(client)

    assert response.status_code == 303
    trade_point_id = trade_point_id_from(response)
    assert response.headers["location"] == f"/account/points/{trade_point_id}?notice=trade_point_created"
    [trade_point] = _trade_points()
    assert trade_point["moderation_status"] == "pending"
    assert trade_point["moderation_requested_at"] is not None
    assert trade_point["opening_hours"]["mon"] == [{"opens": "08:00", "closes": "17:00"}]
    assert trade_point["opening_hours"]["sun"] == []
    assert trade_point["payment_methods"] == ["cash", "card"]

    page = client.get(response.headers["location"])
    assert page.status_code == 200
    assert page.headers["cache-control"] == "no-store"
    assert "Точка создана и отправлена на проверку" in page.text
    assert "Точка на проверке с" in page.text
    assert "Добавлять товары можно после одобрения точки" in page.text
    assert f"/account/points/{trade_point_id}/products/new" not in parse_page(page.text).links


def test_menu_leads_to_the_trade_point_page(client: TestClient) -> None:
    register(client)
    confirm_email()
    trade_point_id = trade_point_id_from(create_trade_point(client))

    response = client.get("/account/points?notice=password_changed", follow_redirects=False)
    tampered = client.get("/account/points?notice=%0d%0aSet-Cookie:x", follow_redirects=False)

    assert response.headers["location"] == f"/account/points/{trade_point_id}?notice=password_changed"
    # Код уведомления не из букв и подчёркиваний дальше не передаётся
    assert tampered.headers["location"] == f"/account/points/{trade_point_id}"


def test_address_is_required_for_store(client: TestClient) -> None:
    register(client)
    confirm_email()

    response = create_trade_point(client, address="   ")

    assert response.status_code == 400
    assert "Укажите адрес" in response.text
    # Введённое возвращается в форму
    assert 'value="Сантехника у Сергея"' in response.text
    assert _trade_points() == []


def test_home_based_trade_point_may_have_no_address(client: TestClient) -> None:
    register(client)
    confirm_email()

    response = create_trade_point(client, kind="home_based", address="")

    assert response.status_code == 303
    [trade_point] = _trade_points()
    assert trade_point["kind"] == "home_based"
    assert trade_point["address"] is None


def test_wrong_hours_and_unknown_city_are_explained(client: TestClient) -> None:
    register(client)
    confirm_email()

    response = create_trade_point(
        client, city_id=str(uuid.uuid4()), hours_tue_opens="18:00", hours_tue_closes="09:00"
    )

    assert response.status_code == 400
    assert "Проверьте время работы во вторник" in response.text
    assert _trade_points() == []

    response = create_trade_point(client, city_id=str(uuid.uuid4()))
    assert "Выберите город из списка" in response.text


def test_free_tariff_allows_one_trade_point(client: TestClient) -> None:
    register(client)
    confirm_email()
    trade_point_id = trade_point_id_from(create_trade_point(client))

    second = create_trade_point(client, name="Вторая точка")

    assert second.status_code == 403
    assert "На вашем тарифе можно открыть 1 точку" in second.text
    assert len(_trade_points()) == 1
    assert "Ещё точки — в тарифе Pro" in client.get("/account/points/new").text
    page = parse_page(client.get(f"/account/points/{trade_point_id}").text)
    assert any(button.get("popovertarget") == "pro-dialog" for button in page.buttons)
    assert "/account/points/new" not in page.links


# Заготовка тарифа: когда тариф даст больше точек, проверка, форма и замок
# не меняются — меняется только таблица пределов
def test_bigger_tariff_limit_allows_second_trade_point(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(
        TARIFF_LIMITS, Tariff.FREE, replace(TARIFF_LIMITS[Tariff.FREE], max_trade_points=2)
    )
    register(client)
    confirm_email()
    first_id = trade_point_id_from(create_trade_point(client))

    assert "/account/points/new" in parse_page(client.get(f"/account/points/{first_id}").text).links
    second = create_trade_point(client, name="Вторая точка")

    assert second.status_code == 303
    assert len(_trade_points()) == 2


def test_changing_hours_keeps_approval(client: TestClient) -> None:
    trade_point_id = seller_with_approved_trade_point(client)

    response = _edit(client, trade_point_id, hours_sat_closed="yes")

    assert response.headers["location"] == f"/account/points/{trade_point_id}?notice=trade_point_saved"
    assert _status(trade_point_id) == "approved"


def test_changing_text_sends_trade_point_to_moderation_again(client: TestClient) -> None:
    trade_point_id = seller_with_approved_trade_point(client)

    response = _edit(client, trade_point_id, name="Сантехника и плитка")

    assert response.headers["location"] == f"/account/points/{trade_point_id}?notice=trade_point_resubmitted"
    assert _status(trade_point_id) == "pending"


def test_saving_rejected_trade_point_resubmits_it(client: TestClient) -> None:
    trade_point_id = seller_with_approved_trade_point(client)
    set_trade_point_status(trade_point_id, "rejected")

    assert "Точка не прошла проверку" in client.get(f"/account/points/{trade_point_id}").text
    _edit(client, trade_point_id)

    assert _status(trade_point_id) == "pending"


def test_edit_form_is_filled_from_trade_point(client: TestClient) -> None:
    trade_point_id = seller_with_approved_trade_point(client)

    page = parse_page(client.get(f"/account/points/{trade_point_id}/edit").text)

    fields = {field.get("name"): field for field in page.inputs}
    assert fields["name"]["value"] == "Сантехника у Сергея"
    assert fields["hours_mon_opens"]["value"] == "08:00"
    assert "checked" in fields["hours_sun_closed"]


def test_trade_point_is_deleted_with_products(client: TestClient) -> None:
    trade_point_id = seller_with_approved_trade_point(client)
    add_product(client, trade_point_id)

    edit_page = client.get(f"/account/points/{trade_point_id}/edit")
    response = _delete(client, trade_point_id)
    repeated = _delete(client, trade_point_id)

    assert "Вместе с точкой удалятся её товары: 1." in edit_page.text
    assert response.headers["location"] == "/account/points?notice=trade_point_deleted"
    assert repeated.headers["location"] == "/account/points"
    assert _trade_points() == []
    assert query("SELECT id FROM products") == []
    # Предел тарифа освободился — можно открыть новую точку
    assert create_trade_point(client).status_code == 303


def test_other_sellers_trade_point_is_not_found(client: TestClient) -> None:
    trade_point_id = seller_with_approved_trade_point(client)
    log_out(client)
    register(client, email=OTHER_SELLER_EMAIL)
    confirm_email(OTHER_SELLER_EMAIL)

    pages = [
        client.get(f"/account/points/{trade_point_id}"),
        client.get(f"/account/points/{trade_point_id}/edit"),
        _edit(client, trade_point_id, name="Чужое название"),
    ]
    deleted = _delete(client, trade_point_id)

    for page in pages:
        assert page.status_code == 404
        assert "Точка не найдена" in page.text
    # Чужую точку «удалить» нельзя: ответ как у повторного удаления
    assert deleted.headers["location"] == "/account/points"
    assert [row["name"] for row in _trade_points()] == ["Сантехника у Сергея"]


# Кривой id в адресе — наша страница «не найдено», а не JSON 422
# с введённым значением
def test_wrong_id_in_address_shows_not_found_page(client: TestClient) -> None:
    register(client)

    response = client.get("/account/points/not-a-uuid-zz")

    assert response.status_code == 404
    assert response.headers["content-type"].startswith("text/html")
    assert "Точка не найдена" in response.text
    assert "not-a-uuid-zz" not in response.text


def test_forms_require_csrf_token(client: TestClient) -> None:
    trade_point_id = seller_with_approved_trade_point(client)

    created = client.post("/account/points/new", data=trade_point_form(), follow_redirects=False)
    edited = client.post(
        f"/account/points/{trade_point_id}/edit",
        data=trade_point_form(name="Без токена"),
        follow_redirects=False,
    )
    deleted = client.post(f"/account/points/{trade_point_id}/delete", follow_redirects=False)

    assert created.status_code == edited.status_code == deleted.status_code == 403
    assert [row["name"] for row in _trade_points()] == ["Сантехника у Сергея"]


def test_invisible_characters_are_removed_from_text(client: TestClient) -> None:
    register(client)
    confirm_email()

    response = create_trade_point(client, name="Сантехника\x00 у‮ Сергея")

    assert response.status_code == 303
    assert _trade_points()[0]["name"] == "Сантехника у Сергея"


def test_trade_point_header_shows_hours_and_payment(client: TestClient) -> None:
    trade_point_id = seller_with_approved_trade_point(client)

    page = client.get(f"/account/points/{trade_point_id}").text

    assert "Магазин · Донецк, ул. Артёма, 1" in page
    assert "Оплата: наличные, карта" in page
    assert "Часы по дням" in page
    assert "Одобрена" in page


def test_admin_cannot_use_seller_forms(client: TestClient) -> None:
    sign_in_as(client, "seller")
    make_admin()

    response = client.post(
        "/account/points/new",
        data={**trade_point_form(), "csrf_token": csrf_token_from(client, "/account/settings")},
        follow_redirects=False,
    )

    assert response.headers["location"] == "/account"
    assert _trade_points() == []
