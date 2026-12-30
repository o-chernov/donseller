import re
import uuid

import pytest
from conftest import (
    TEST_INN_12_DIGITS,
    Letter,
    add_product,
    approved_content,
    category_id,
    city_id,
    confirm_email,
    create_trade_point,
    csrf_token_from,
    deliver_outbox_events,
    has_post_form,
    log_in,
    log_out,
    make_admin,
    new_photo_id,
    own_photo_id,
    parse_page,
    product_form,
    product_id_from,
    query,
    register,
    seller_with_approved_trade_point,
    set_trade_point_status,
    trade_point_form,
    trade_point_id_from,
    trade_point_slug,
)
from fastapi.testclient import TestClient

from app.core.file_storage import get_file_storage
from app.core.settings import settings

# Раздел админа «Проверка»: очередь точек и товаров, одобрение и отказ одним
# правилом catalog, журнал решений, причина отказа с контактами у продавца
# и письма продавцу

SELLER_EMAIL = "ivan@example.com"
ADMIN_EMAIL = "boss@example.com"
TRADE_POINT_QUEUE = "/account/moderation"
PRODUCT_QUEUE = "/account/moderation/products"
CONTACTS = ("mailto:chernovoleg721@yandex.ru", "https://t.me/chernov_developer")


# Войти админом: первый раз — регистрация и роль в базе, потом — вход
def _admin_signs_in(client: TestClient) -> None:
    log_out(client)
    if query("SELECT id FROM users WHERE email = :email", email=ADMIN_EMAIL):
        log_in(client, email=ADMIN_EMAIL)
    else:
        register(client, email=ADMIN_EMAIL)
        make_admin(ADMIN_EMAIL)


def _seller_signs_in(client: TestClient, email: str = SELLER_EMAIL) -> None:
    log_out(client)
    log_in(client, email=email)


# Продавец с подтверждённым email и точкой на проверке. Возвращает id точки
def _seller_with_pending_trade_point(
    client: TestClient, email: str = SELLER_EMAIL, **overrides: object
) -> str:
    register(client, email=email)
    confirm_email(email)
    return trade_point_id_from(create_trade_point(client, **overrides))


# Продавец с одобренной точкой и товаром на проверке: (id точки, id товара)
def _seller_with_pending_product(client: TestClient, **overrides: object) -> tuple[str, str]:
    trade_point_id = seller_with_approved_trade_point(client)
    return trade_point_id, product_id_from(add_product(client, trade_point_id, **overrides))


# Версия записи — время отправки на проверку, как его кладёт в форму страница
def _requested_at(table: str, item_id: str) -> str:
    rows = query(
        f"SELECT moderation_requested_at FROM {table} WHERE id = :id", id=uuid.UUID(item_id)
    )
    return rows[0]["moderation_requested_at"].isoformat()


def _status(table: str, item_id: str) -> str:
    rows = query(f"SELECT moderation_status FROM {table} WHERE id = :id", id=uuid.UUID(item_id))
    return rows[0]["moderation_status"]


def _decide(client: TestClient, path: str, requested_at: str, **fields: str):
    data = {
        "requested_at": requested_at,
        "shown": "50",
        "row": "1",
        "csrf_token": csrf_token_from(client, TRADE_POINT_QUEUE),
        **fields,
    }
    return client.post(path, data=data, follow_redirects=False)


def _approve_trade_point(client: TestClient, trade_point_id: str, requested_at: str | None = None):
    if requested_at is None:
        requested_at = _requested_at("trade_points", trade_point_id)
    return _decide(
        client, f"/account/moderation/trade-points/{trade_point_id}/approve", requested_at
    )


def _reject_trade_point(
    client: TestClient,
    trade_point_id: str,
    reason: str = "unclear_text",
    comment: str = "",
    requested_at: str | None = None,
):
    if requested_at is None:
        requested_at = _requested_at("trade_points", trade_point_id)
    return _decide(
        client,
        f"/account/moderation/trade-points/{trade_point_id}/reject",
        requested_at,
        reason=reason,
        comment=comment,
    )


def _approve_product(client: TestClient, product_id: str, requested_at: str | None = None):
    if requested_at is None:
        requested_at = _requested_at("products", product_id)
    return _decide(client, f"/account/moderation/products/{product_id}/approve", requested_at)


def _reject_product(
    client: TestClient, product_id: str, reason: str = "unclear_text", comment: str = ""
):
    return _decide(
        client,
        f"/account/moderation/products/{product_id}/reject",
        _requested_at("products", product_id),
        reason=reason,
        comment=comment,
    )


def _catalog_events() -> list[dict]:
    return query(
        "SELECT name, payload FROM outbox_events WHERE name LIKE 'catalog.%' ORDER BY created_at"
    )


def _letters_with_subject(letters: list[Letter], subject: str) -> list[Letter]:
    return [letter for letter in letters if letter.subject == subject]


@pytest.mark.parametrize("item", ["trade-points", "products"])
@pytest.mark.parametrize("verdict", ["approve", "reject"])
def test_decision_after_city_stops_recruiting(client: TestClient, item: str, verdict: str) -> None:
    if item == "trade-points":
        item_id = _seller_with_pending_trade_point(client)
        table = "trade_points"
    else:
        _, item_id = _seller_with_pending_product(client)
        table = "products"
    _admin_signs_in(client)
    requested_at = _requested_at(table, item_id)
    events_before = _catalog_events()
    query("UPDATE cities SET stage = 'soon' WHERE id = :id", id=uuid.UUID(city_id()))

    response = _decide(
        client, f"/account/moderation/{item}/{item_id}/{verdict}", requested_at, reason="unclear_text"
    )

    assert response.status_code == 409
    assert _status(table, item_id) == "pending"
    assert query("SELECT id FROM moderation_decisions WHERE item_id = :id", id=uuid.UUID(item_id)) == []
    assert _catalog_events() == events_before


# Доступ


@pytest.mark.parametrize("role", ["seller", "buyer"])
def test_only_admin_opens_moderation(client: TestClient, role: str) -> None:
    register(client, role=role)

    for path in (TRADE_POINT_QUEUE, PRODUCT_QUEUE):
        response = client.get(path, follow_redirects=False)
        assert response.status_code == 303
        assert response.headers["location"] == "/account"


def test_seller_cannot_approve_own_trade_point(client: TestClient) -> None:
    trade_point_id = _seller_with_pending_trade_point(client)

    response = client.post(
        f"/account/moderation/trade-points/{trade_point_id}/approve",
        data={
            "requested_at": _requested_at("trade_points", trade_point_id),
            "csrf_token": csrf_token_from(client, "/account/settings"),
        },
        follow_redirects=False,
    )

    assert response.headers["location"] == "/account"
    assert _status("trade_points", trade_point_id) == "pending"
    assert query("SELECT id FROM moderation_decisions") == []


def test_decisions_require_csrf_token(client: TestClient) -> None:
    trade_point_id = _seller_with_pending_trade_point(client)
    _admin_signs_in(client)

    response = client.post(
        f"/account/moderation/trade-points/{trade_point_id}/approve",
        data={"requested_at": _requested_at("trade_points", trade_point_id), "shown": "50"},
        follow_redirects=False,
    )

    assert response.status_code == 403
    assert "Страница устарела" in response.text
    assert _status("trade_points", trade_point_id) == "pending"


# Очередь


def test_admin_sees_trade_point_text_and_seller(client: TestClient) -> None:
    trade_point_id = _seller_with_pending_trade_point(
        client, description="Ванны и смесители\nДоставка по городу"
    )
    _admin_signs_in(client)

    response = client.get(TRADE_POINT_QUEUE)

    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    assert "Сантехника у Сергея" in response.text
    assert "Магазин · Донецк · ivan@example.com" in response.text
    assert "ул. Артёма, 1" in response.text
    assert "Ванны и смесители\nДоставка по городу" in response.text
    assert f'value="{_requested_at("trade_points", trade_point_id)}"' in response.text
    assert 'Точки <span class="section-tabs__count">1</span>' in response.text


def test_admin_sees_product_with_its_trade_point(client: TestClient) -> None:
    _seller_with_pending_product(client, description="Сиденье с микролифтом")
    _admin_signs_in(client)

    page = client.get(PRODUCT_QUEUE).text

    assert "Унитаз-компакт Cersanit Parva" in page
    # Разряды и знак рубля отделены неразрывным пробелом
    assert "Сантехника · 12 500 ₽" in page
    assert "Точка «Сантехника у Сергея» · Магазин · Донецк · ivan@example.com" in page
    assert "Сиденье с микролифтом" in page
    assert 'Товары <span class="section-tabs__count">1</span>' in page


def test_queue_shows_longest_waiting_first(client: TestClient) -> None:
    first_id = _seller_with_pending_trade_point(client, name="Отправлена первой")
    log_out(client)
    second_id = _seller_with_pending_trade_point(
        client, email="petr@example.com", name="Ждёт дольше всех"
    )
    # Порядок — по времени отправки на проверку, а не по созданию
    query(
        "UPDATE trade_points SET moderation_requested_at ="
        " (SELECT moderation_requested_at FROM trade_points WHERE id = :first_id)"
        " - interval '1 hour' WHERE id = :second_id",
        first_id=uuid.UUID(first_id),
        second_id=uuid.UUID(second_id),
    )
    _admin_signs_in(client)

    page = client.get(TRADE_POINT_QUEUE).text

    assert page.index("Ждёт дольше всех") < page.index("Отправлена первой")


def test_queue_skips_what_nobody_can_see_yet(client: TestClient) -> None:
    trade_point_id = seller_with_approved_trade_point(client)
    add_product(client, trade_point_id, name="Унитаз на витрине")
    hidden_id = product_id_from(add_product(client, trade_point_id, name="Скрытый унитаз"))
    query("UPDATE products SET is_hidden = true WHERE id = :id", id=uuid.UUID(hidden_id))
    log_out(client)
    other_point_id = seller_with_approved_trade_point(client, email="petr@example.com")
    add_product(client, other_point_id, name="Раковина точки на проверке")
    set_trade_point_status(other_point_id, "pending")
    log_out(client)
    _seller_with_pending_trade_point(client, email="blocked@example.com", name="Точка заблокированного")
    query("UPDATE users SET status = 'blocked' WHERE email = 'blocked@example.com'")
    _admin_signs_in(client)

    trade_points_page = client.get(TRADE_POINT_QUEUE).text
    products_page = client.get(PRODUCT_QUEUE).text

    assert "Унитаз на витрине" in products_page
    assert "Скрытый унитаз" not in products_page
    assert "Раковина точки на проверке" not in products_page
    assert "Точка заблокированного" not in trade_points_page
    # На проверке — только точка Петра: сначала решают её, потом её товары
    assert 'Точки <span class="section-tabs__count">1</span>' in trade_points_page
    assert 'Товары <span class="section-tabs__count">1</span>' in products_page


def test_empty_queue_says_everything_is_checked(client: TestClient) -> None:
    _admin_signs_in(client)

    page = client.get(TRADE_POINT_QUEUE).text

    assert "Всё проверено" in page
    assert "Точек на проверке нет." in page


def test_long_queue_grows_by_fifty(client: TestClient) -> None:
    trade_point_id = seller_with_approved_trade_point(client)
    query(
        "INSERT INTO products (id, trade_point_id, category_id, name, search_key, price,"
        " price_unit, availability, is_hidden, condition, has_marking_code,"
        " moderation_status, moderation_requested_at)"
        " SELECT gen_random_uuid(), :trade_point_id, :category_id, 'Товар ' || n, 'товар ' || n,"
        " 100, 'piece', 'in_stock', false, 'new', false, 'pending',"
        " now() + n * interval '1 second'"
        " FROM generate_series(1, 51) AS n",
        trade_point_id=uuid.UUID(trade_point_id),
        category_id=uuid.UUID(category_id()),
    )
    _admin_signs_in(client)

    first_portion = client.get(PRODUCT_QUEUE).text
    second_portion = client.get(f"{PRODUCT_QUEUE}?shown=100").text

    assert "Показано: 50." in first_portion
    assert 'href="/account/moderation/products?shown=100#item-51"' in first_portion
    assert "Показано: 51." in second_portion
    assert "Показать ещё" not in second_portion


# Решения


def test_approve_button_only_opens_confirmation(client: TestClient) -> None:
    trade_point_id = _seller_with_pending_trade_point(client)
    _admin_signs_in(client)

    response = client.get(TRADE_POINT_QUEUE)
    page = parse_page(response.text)

    # Видимая «Одобрить» и «Отмена» только открывают и закрывают окно
    approve_window_buttons = [
        button for button in page.buttons if button.get("popovertarget") == "approve-1"
    ]
    assert len(approve_window_buttons) == 2
    assert all(button.get("type") == "button" for button in approve_window_buttons)
    # Форму одобрения отправляет только кнопка внутри окна
    approve_path = f"/account/moderation/trade-points/{trade_point_id}/approve"
    assert has_post_form(page, approve_path)
    assert re.search(
        rf'id="approve-1" popover[^>]*>\s*<form[^>]*action="{approve_path}"', response.text
    )


def test_admin_approves_trade_point(client: TestClient) -> None:
    trade_point_id = _seller_with_pending_trade_point(client)
    requested_at = _requested_at("trade_points", trade_point_id)
    _admin_signs_in(client)

    response = _approve_trade_point(client, trade_point_id)

    assert response.status_code == 303
    assert (
        response.headers["location"]
        == "/account/moderation?shown=50&notice=trade_point_approved#item-1"
    )
    assert _status("trade_points", trade_point_id) == "approved"
    journal = query(
        "SELECT id, item_kind, item_id, seller_id, verdict, reason, comment, moderator_kind,"
        " admin_id, moderation_requested_at, checked_content FROM moderation_decisions"
    )
    assert len(journal) == 1
    decision = journal[0]
    seller_id = query("SELECT id FROM users WHERE email = :email", email=SELLER_EMAIL)[0]["id"]
    admin_id = query("SELECT id FROM users WHERE email = :email", email=ADMIN_EMAIL)[0]["id"]
    assert decision["item_kind"] == "trade_point"
    assert decision["item_id"] == uuid.UUID(trade_point_id)
    assert decision["seller_id"] == seller_id
    assert decision["verdict"] == "approved"
    assert decision["reason"] is None and decision["comment"] is None
    assert decision["moderator_kind"] == "admin"
    assert decision["admin_id"] == admin_id
    assert decision["moderation_requested_at"].isoformat() == requested_at
    assert decision["checked_content"] == {
        "name": "Сантехника у Сергея",
        "slug": trade_point_slug(trade_point_id),
        "address": "ул. Артёма, 1",
        "location_details": None,
        "opening_hours_note": None,
        "description": "Унитазы, ванны и смесители в наличии и под заказ",
        "categories": "Сантехника",
        "city": "Донецк",
        "city_id": city_id(),
        "legal_status": "individual_entrepreneur",
        "inn": TEST_INN_12_DIGITS,
        # Постоянное фото продавца из conftest: его id — id самого продавца
        "photos": [str(seller_id)],
        "avatar": None,
    }
    assert _catalog_events() == [
        {"name": "catalog.trade_point_approved", "payload": {"decision_id": str(decision["id"])}}
    ]
    assert "Точка одобрена" in client.get(response.headers["location"]).text
    # После одобрения продавец может добавлять товары
    _seller_signs_in(client)
    assert add_product(client, trade_point_id).status_code == 303


def test_seller_sees_why_trade_point_was_rejected(client: TestClient) -> None:
    trade_point_id = _seller_with_pending_trade_point(client)
    _admin_signs_in(client)

    response = _reject_trade_point(
        client, trade_point_id, reason="contacts_in_text", comment="Уберите телефон из описания"
    )

    assert (
        response.headers["location"]
        == "/account/moderation?shown=50&notice=trade_point_rejected#item-1"
    )
    assert _status("trade_points", trade_point_id) == "rejected"
    _seller_signs_in(client)
    for path in (f"/account/points/{trade_point_id}", f"/account/points/{trade_point_id}/edit"):
        page = client.get(path).text
        assert "Точка не прошла проверку" in page
        assert "Причина: Контакты в тексте. Уберите телефон, ссылки и соцсети" in page
        assert "Комментарий проверяющего: Уберите телефон из описания" in page
        assert "Не согласны с решением? Напишите нам" in page
        for contact in CONTACTS:
            assert contact in page


def test_resubmitted_trade_point_comes_back_with_previous_check(client: TestClient) -> None:
    trade_point_id = _seller_with_pending_trade_point(client)
    _admin_signs_in(client)
    _reject_trade_point(client, trade_point_id, reason="misleading_info")
    _seller_signs_in(client)

    form = trade_point_form(slug=trade_point_slug(trade_point_id), address="ул. Артёма, 2")
    form["csrf_token"] = csrf_token_from(client, "/account/settings")
    client.post(f"/account/points/{trade_point_id}/edit", data=form)

    assert _status("trade_points", trade_point_id) == "pending"
    assert "Недостоверные данные" not in client.get(f"/account/points/{trade_point_id}").text
    _admin_signs_in(client)
    queue_page = client.get(TRADE_POINT_QUEUE).text
    assert "Прошлая проверка" in queue_page
    assert "отклонена — Недостоверные данные." in queue_page
    assert "Изменилось: адрес." in queue_page


def test_admin_approves_product_without_letter(client: TestClient) -> None:
    _, product_id = _seller_with_pending_product(client)
    _admin_signs_in(client)

    response = _approve_product(client, product_id)

    assert (
        response.headers["location"]
        == "/account/moderation/products?shown=50&notice=product_approved#item-1"
    )
    assert _status("products", product_id) == "approved"
    assert query(
        "SELECT verdict FROM moderation_decisions WHERE item_id = :id", id=uuid.UUID(product_id)
    ) == [{"verdict": "approved"}]
    # Об одобренном товаре письма нет — и события нет
    assert _catalog_events() == []


def test_seller_sees_rejected_product_everywhere(client: TestClient) -> None:
    trade_point_id, product_id = _seller_with_pending_product(client)
    _admin_signs_in(client)
    _reject_product(client, product_id, reason="prohibited_goods", comment="Оружие продавать нельзя")
    _seller_signs_in(client)

    page = client.get(f"/account/points/{trade_point_id}").text
    edit_page = client.get(f"/account/points/{trade_point_id}/products/{product_id}/edit").text
    filtered_page = client.get(f"/account/points/{trade_point_id}?moderation=rejected").text

    # Строка товара: причина и окно «Не согласны?» с контактами
    assert "Не прошёл проверку: Запрещённый товар — Оружие продавать нельзя" in page
    assert f'popovertarget="appeal-{product_id}"' in page
    # Плашка над списком со ссылкой на фильтр
    assert "Отклонено товаров: 1" in page
    assert f'href="/account/points/{trade_point_id}?moderation=rejected"' in page
    assert "Показать отклонённые" not in filtered_page
    # Страница правки
    assert "Товар не прошёл проверку" in edit_page
    assert "Причина: Запрещённый товар. Такие товары нельзя продавать через Donseller." in edit_page
    for contact in CONTACTS:
        assert contact in page
        assert contact in edit_page


def test_rejection_reason_must_fit_the_kind(client: TestClient) -> None:
    _, product_id = _seller_with_pending_product(client)
    _admin_signs_in(client)

    response = _reject_product(client, product_id, reason="not_in_profile")

    assert response.status_code == 400
    assert "Выберите причину отказа из списка" in response.text
    assert _status("products", product_id) == "pending"


def test_other_reason_needs_comment(client: TestClient) -> None:
    trade_point_id = _seller_with_pending_trade_point(client)
    _admin_signs_in(client)

    response = _reject_trade_point(client, trade_point_id, reason="other")

    assert response.status_code == 400
    assert "Для «Другого» напишите комментарий" in response.text
    assert _status("trade_points", trade_point_id) == "pending"


def test_comment_is_limited_cleaned_and_escaped(client: TestClient) -> None:
    trade_point_id = _seller_with_pending_trade_point(client)
    _admin_signs_in(client)

    too_long = _reject_trade_point(client, trade_point_id, reason="other", comment="я" * 501)
    rejected = _reject_trade_point(
        client, trade_point_id, reason="other", comment="Телефон\x00 в описании <b>"
    )

    assert too_long.status_code == 400
    assert "Комментарий длиннее 500 символов" in too_long.text
    assert rejected.status_code == 303
    # NUL база не примет — он стал пробелом
    assert query("SELECT comment FROM moderation_decisions") == [
        {"comment": "Телефон  в описании <b>"}
    ]
    _seller_signs_in(client)
    page = client.get(f"/account/points/{trade_point_id}").text
    assert "Комментарий проверяющего: Телефон  в описании &lt;b&gt;" in page


# Версия и повторы


def test_decision_about_old_version_is_not_applied(client: TestClient) -> None:
    trade_point_id = _seller_with_pending_trade_point(client)
    seen_requested_at = _requested_at("trade_points", trade_point_id)
    # Продавец поправил описание, пока админ смотрел старый текст
    form = trade_point_form(
        slug=trade_point_slug(trade_point_id),
        description="Новое описание: ванны и душевые кабины",
    )
    form["csrf_token"] = csrf_token_from(client, "/account/settings")
    client.post(f"/account/points/{trade_point_id}/edit", data=form)
    _admin_signs_in(client)

    response = _approve_trade_point(client, trade_point_id, requested_at=seen_requested_at)

    assert response.status_code == 409
    assert "Запись изменилась или уже проверена" in response.text
    assert "Новое описание" in response.text
    assert _status("trade_points", trade_point_id) == "pending"
    assert query("SELECT id FROM moderation_decisions") == []


def test_price_change_does_not_block_decision(client: TestClient) -> None:
    trade_point_id, product_id = _seller_with_pending_product(client)
    seen_requested_at = _requested_at("products", product_id)
    form = product_form(price="13 000")
    form["csrf_token"] = csrf_token_from(client, "/account/settings")
    client.post(f"/account/points/{trade_point_id}/products/{product_id}/edit", data=form)
    _admin_signs_in(client)

    response = _approve_product(client, product_id, requested_at=seen_requested_at)

    assert response.status_code == 303
    assert _status("products", product_id) == "approved"


def test_double_click_writes_one_decision(client: TestClient) -> None:
    trade_point_id = _seller_with_pending_trade_point(client)
    requested_at = _requested_at("trade_points", trade_point_id)
    _admin_signs_in(client)

    first = _approve_trade_point(client, trade_point_id, requested_at)
    second = _approve_trade_point(client, trade_point_id, requested_at)

    assert first.status_code == second.status_code == 303
    assert len(query("SELECT id FROM moderation_decisions")) == 1
    assert len(_catalog_events()) == 1


def test_other_decision_after_approval_is_refused(client: TestClient) -> None:
    trade_point_id = _seller_with_pending_trade_point(client)
    requested_at = _requested_at("trade_points", trade_point_id)
    _admin_signs_in(client)
    _approve_trade_point(client, trade_point_id, requested_at)

    response = _reject_trade_point(client, trade_point_id, requested_at=requested_at)

    assert response.status_code == 409
    assert _status("trade_points", trade_point_id) == "approved"
    assert len(query("SELECT id FROM moderation_decisions")) == 1


@pytest.mark.parametrize("requested_at", ["", "вчера", "2026-12-03T10:00:00"])
def test_unreadable_version_is_refused(client: TestClient, requested_at: str) -> None:
    trade_point_id = _seller_with_pending_trade_point(client)
    _admin_signs_in(client)

    response = _approve_trade_point(client, trade_point_id, requested_at=requested_at)

    assert response.status_code == 409
    assert _status("trade_points", trade_point_id) == "pending"


def test_deleted_product_is_not_found(client: TestClient) -> None:
    _, product_id = _seller_with_pending_product(client)
    requested_at = _requested_at("products", product_id)
    query("DELETE FROM products WHERE id = :id", id=uuid.UUID(product_id))
    _admin_signs_in(client)

    response = _approve_product(client, product_id, requested_at=requested_at)

    assert response.status_code == 404
    assert "Товар не найден" in response.text


def test_wrong_id_in_address_is_not_found(client: TestClient) -> None:
    _admin_signs_in(client)

    response = _decide(
        client,
        "/account/moderation/trade-points/not-a-uuid/approve",
        "2026-12-03T10:00:00+00:00",
    )

    assert response.status_code == 404
    assert "Точка не найдена" in response.text


# Фото


def _edit_product(client: TestClient, trade_point_id: str, product_id: str, **overrides: object):
    form = product_form(**overrides)
    form["csrf_token"] = csrf_token_from(client, "/account/settings")
    return client.post(
        f"/account/points/{trade_point_id}/products/{product_id}/edit",
        data=form,
        follow_redirects=False,
    )


# Фото на странице «Проверки»: {id фото: есть ли метка «Новое»}, по порядку
def _photos_to_check(html: str) -> dict[str, bool]:
    links = re.findall(
        r'<a class="moderation-photos__[^"]+" href="/account/media/photos/([^/]+)/large.webp".*?</a>',
        html,
        re.DOTALL,
    )
    blocks = re.findall(
        r'<a class="moderation-photos__[^"]+" href="/account/media/photos/.*?</a>', html, re.DOTALL
    )
    return {
        photo_id: "moderation-photos__new" in block
        for photo_id, block in zip(links, blocks, strict=True)
    }


def test_admin_sees_photos_and_avatar(client: TestClient) -> None:
    register(client)
    confirm_email()
    avatar_id, photo_ids = new_photo_id(512, 512), [new_photo_id(), new_photo_id()]
    create_trade_point(client, photo_ids=photo_ids, avatar_photo_id=avatar_id)
    _admin_signs_in(client)

    html = client.get(TRADE_POINT_QUEUE).text

    # Первая проверка: новое всё, поэтому меток нет
    assert _photos_to_check(html) == {photo_id: False for photo_id in (avatar_id, *photo_ids)}
    assert "<span>Аватарка</span>" in html
    assert any(src and src.endswith("/static/js/photo-viewer.js") for src in parse_page(html).scripts)


def test_point_decision_covers_gallery_and_avatar_of_the_checked_version(client: TestClient) -> None:
    register(client)
    confirm_email()
    gallery = [new_photo_id(), new_photo_id()]
    avatar = new_photo_id()
    point = trade_point_id_from(create_trade_point(client, photo_ids=gallery, avatar_photo_id=avatar))
    keys = [f"photos/{photo}/small.webp" for photo in [*gallery, avatar]]
    for key in keys:
        get_file_storage().save(key, key.encode(), "image/webp")
    _admin_signs_in(client)
    for key in keys:
        assert client.get(f"/account/media/{key}").content == key.encode()
        assert client.get(f"/media/public/{key}").status_code == 404

    version = _requested_at("trade_points", point)
    assert _approve_trade_point(client, point, version).status_code == 303
    content = approved_content("trade_point", point, version)
    assert content["photos"] == sorted(gallery)
    assert content["avatar"] == avatar
    for key in keys:
        assert client.get(f"/account/media/{key}").status_code == 404
    client.cookies.clear()
    for key in keys:
        assert client.get(f"/media/public/{key}").content == key.encode()


def test_approval_snapshot_can_include_photos_no_longer_on_the_product(client: TestClient) -> None:
    """При сверке старых файлов нельзя восстанавливать размещения из одного журнала."""
    point = seller_with_approved_trade_point(client)
    kept, removed = new_photo_id(), new_photo_id()
    product = product_id_from(add_product(client, point, photo_ids=[kept, removed]))
    version = _requested_at("products", product)
    for photo in (kept, removed):
        get_file_storage().save(f"photos/{photo}/large.webp", photo.encode(), "image/webp")
    _admin_signs_in(client)
    assert _approve_product(client, product, version).status_code == 303
    _seller_signs_in(client)
    assert _edit_product(client, point, product, photo_ids=[kept]).status_code == 303

    assert _status("products", product) == "approved"
    assert _requested_at("products", product) == version
    assert approved_content("product", product, version)["photos"] == sorted([kept, removed])
    assert client.get(f"/account/media/photos/{removed}/large.webp").content == removed.encode()
    client.cookies.clear()
    assert client.get(f"/media/public/photos/{kept}/large.webp").content == kept.encode()
    assert client.get(f"/media/public/photos/{removed}/large.webp").status_code == 404


def test_new_photos_are_marked_after_previous_check(client: TestClient) -> None:
    trade_point_id = seller_with_approved_trade_point(client)
    kept, removed = new_photo_id(), new_photo_id()
    product_id = product_id_from(add_product(client, trade_point_id, photo_ids=[kept, removed]))
    _admin_signs_in(client)
    _approve_product(client, product_id)
    _seller_signs_in(client)
    added = new_photo_id()

    _edit_product(client, trade_point_id, product_id, photo_ids=[added, kept])

    _admin_signs_in(client)
    html = client.get(PRODUCT_QUEUE).text
    assert _photos_to_check(html) == {added: True, kept: False}
    assert "Изменилось: фото." in html


def test_new_avatar_is_marked(client: TestClient) -> None:
    trade_point_id = _seller_with_pending_trade_point(client)
    _admin_signs_in(client)
    _approve_trade_point(client, trade_point_id)
    _seller_signs_in(client)
    avatar_id = new_photo_id(512, 512)
    form = trade_point_form(slug=trade_point_slug(trade_point_id), avatar_photo_id=avatar_id)
    form["csrf_token"] = csrf_token_from(client, "/account/settings")

    client.post(f"/account/points/{trade_point_id}/edit", data=form)

    photo_id = own_photo_id()
    _admin_signs_in(client)
    html = client.get(TRADE_POINT_QUEUE).text
    assert _photos_to_check(html) == {avatar_id: True, photo_id: False}
    assert "Изменилось: аватарка." in html


# Решения, принятые до появления фото: сравнивать не с чем — ни меток,
# ни «изменилось: фото». И не «текст и фото не изменились»: фото в копии нет
def test_decisions_made_before_photos_do_not_mark_anything(client: TestClient) -> None:
    trade_point_id, product_id = _seller_with_pending_product(client)
    _admin_signs_in(client)
    _reject_product(client, product_id)
    query("UPDATE moderation_decisions SET checked_content = checked_content - 'photos'")
    _seller_signs_in(client)

    _edit_product(client, trade_point_id, product_id)

    _admin_signs_in(client)
    html = client.get(PRODUCT_QUEUE).text
    assert set(_photos_to_check(html).values()) == {False}
    assert "Из записанного в прошлой проверке ничего не изменилось." in html
    assert "Текст и фото не изменились." not in html


# Полная копия без правок — «текст и фото не изменились»
def test_unchanged_complete_copy_says_nothing_changed(client: TestClient) -> None:
    trade_point_id, product_id = _seller_with_pending_product(client)
    _admin_signs_in(client)
    _reject_product(client, product_id)
    _seller_signs_in(client)

    _edit_product(client, trade_point_id, product_id)

    _admin_signs_in(client)
    html = client.get(PRODUCT_QUEUE).text
    assert "Текст и фото не изменились." in html


# Продавец убрал фото с телефоном, пока админ его отклонял: в журнале не должно
# появиться отказа без самого фото
def test_decision_about_removed_photo_is_not_applied(client: TestClient) -> None:
    trade_point_id = seller_with_approved_trade_point(client)
    with_phone = new_photo_id()
    product_id = product_id_from(
        add_product(client, trade_point_id, photo_ids=[own_photo_id(), with_phone])
    )
    seen_requested_at = _requested_at("products", product_id)
    _edit_product(client, trade_point_id, product_id)
    _admin_signs_in(client)

    response = _decide(
        client,
        f"/account/moderation/products/{product_id}/reject",
        seen_requested_at,
        reason="contacts_on_photo",
        comment="",
    )

    assert response.status_code == 409
    assert query("SELECT id FROM moderation_decisions") == []
    assert with_phone not in _photos_to_check(response.text)


def test_photo_reorder_does_not_block_decision(client: TestClient) -> None:
    trade_point_id = seller_with_approved_trade_point(client)
    first, second = new_photo_id(), new_photo_id()
    product_id = product_id_from(add_product(client, trade_point_id, photo_ids=[first, second]))
    seen_requested_at = _requested_at("products", product_id)
    _edit_product(client, trade_point_id, product_id, photo_ids=[second, first])
    _admin_signs_in(client)

    response = _approve_product(client, product_id, requested_at=seen_requested_at)

    assert response.status_code == 303
    [decision] = query("SELECT checked_content FROM moderation_decisions")
    assert decision["checked_content"]["photos"] == sorted([first, second])


# Причины про фото: у админа в списке, у продавца — с подсказкой, что сделать
@pytest.mark.parametrize(
    ("reason", "name", "hint"),
    [
        ("poor_photo", "Некачественное фото", "Снимите при дневном свете"),
        ("photo_mismatch", "Фото не соответствует", "Поставьте фото того, что продаёте"),
        ("contacts_on_photo", "Контакты или реклама на фото", "Уберите фото с телефоном"),
        ("someone_elses_photo", "Чужое фото", "Снимите сами"),
    ],
)
def test_photo_rejection_reasons(
    client: TestClient, sent_letters: list[Letter], reason: str, name: str, hint: str
) -> None:
    trade_point_id, product_id = _seller_with_pending_product(client)
    _admin_signs_in(client)
    assert f'<option value="{reason}">{name}</option>' in client.get(PRODUCT_QUEUE).text
    assert f'<option value="{reason}">{name}</option>' not in client.get(TRADE_POINT_QUEUE).text

    _reject_product(client, product_id, reason=reason)

    _seller_signs_in(client)
    page = client.get(f"/account/points/{trade_point_id}").text
    assert f"Не прошёл проверку: {name}" in page
    assert hint in page
    deliver_outbox_events()
    [letter] = _letters_with_subject(sent_letters, "Товар на Donseller не прошёл проверку")
    assert f"Причина: {name}." in letter.text
    assert hint in letter.text
    assert hint in letter.html


# Журнал


def test_journal_keeps_decision_after_product_is_deleted(client: TestClient) -> None:
    trade_point_id, product_id = _seller_with_pending_product(client)
    _admin_signs_in(client)
    _reject_product(client, product_id, reason="prohibited_goods")
    _seller_signs_in(client)

    client.post(
        f"/account/points/{trade_point_id}/products/{product_id}/delete",
        data={"csrf_token": csrf_token_from(client, "/account/settings")},
    )

    assert query("SELECT id FROM products") == []
    journal = query("SELECT item_id, reason, checked_content FROM moderation_decisions")
    assert journal[0]["item_id"] == uuid.UUID(product_id)
    assert journal[0]["reason"] == "prohibited_goods"
    assert journal[0]["checked_content"]["name"] == "Унитаз-компакт Cersanit Parva"


# Письма


def test_seller_gets_letter_when_trade_point_is_approved(
    client: TestClient, sent_letters: list[Letter]
) -> None:
    trade_point_id = _seller_with_pending_trade_point(client)
    _admin_signs_in(client)
    _approve_trade_point(client, trade_point_id)

    deliver_outbox_events()

    letters = _letters_with_subject(sent_letters, "Точка на Donseller одобрена")
    assert len(letters) == 1
    letter = letters[0]
    link = f"{settings.FRONTEND_URL}/account/points/{trade_point_id}/products/new"
    assert letter.recipient == SELLER_EMAIL
    assert "Ваша точка «Сантехника у Сергея» прошла проверку." in letter.text
    assert link in letter.text
    assert letter.html.startswith("<!doctype html>")
    assert f'href="{link}"' in letter.html


def test_trade_point_rejection_letter_has_reason_and_contacts(
    client: TestClient, sent_letters: list[Letter]
) -> None:
    trade_point_id = _seller_with_pending_trade_point(client)
    _admin_signs_in(client)
    _reject_trade_point(client, trade_point_id, reason="not_in_profile", comment="Только канцелярия")

    deliver_outbox_events()

    letter = _letters_with_subject(sent_letters, "Точка на Donseller не прошла проверку")[0]
    assert letter.recipient == SELLER_EMAIL
    assert "Точка «Сантехника у Сергея» не прошла проверку." in letter.text
    assert "Причина: Не по профилю Donseller. Donseller — для товаров" in letter.text
    assert "Комментарий проверяющего: Только канцелярия" in letter.text
    assert f"{settings.FRONTEND_URL}/account/points/{trade_point_id}/edit" in letter.text
    assert "Почта: chernovoleg721@yandex.ru" in letter.text
    assert "Telegram: @chernov_developer" in letter.text
    for contact in CONTACTS:
        assert contact in letter.html


def test_product_rejection_letter_leads_to_product(
    client: TestClient, sent_letters: list[Letter]
) -> None:
    trade_point_id, product_id = _seller_with_pending_product(client)
    _admin_signs_in(client)
    _reject_product(client, product_id, reason="offensive_text")

    deliver_outbox_events()

    letter = _letters_with_subject(sent_letters, "Товар на Donseller не прошёл проверку")[0]
    assert "Товар «Унитаз-компакт Cersanit Parva» не прошёл проверку." in letter.text
    assert "Причина: Оскорбительный текст. Уберите грубые и оскорбительные слова." in letter.text
    assert "Комментарий проверяющего" not in letter.text
    assert (
        f"{settings.FRONTEND_URL}/account/points/{trade_point_id}/products/{product_id}/edit"
        in letter.text
    )


# Продавец удалил товар раньше, чем ушло письмо: ссылке некуда вести
def test_no_letter_about_deleted_product(client: TestClient, sent_letters: list[Letter]) -> None:
    _, product_id = _seller_with_pending_product(client)
    _admin_signs_in(client)
    _reject_product(client, product_id)
    query("DELETE FROM products WHERE id = :id", id=uuid.UUID(product_id))

    deliver_outbox_events()

    assert _letters_with_subject(sent_letters, "Товар на Donseller не прошёл проверку") == []


# Заблокированному кабинет закрыт — письмо со ссылкой в кабинет не нужно
def test_no_letter_to_blocked_seller(client: TestClient, sent_letters: list[Letter]) -> None:
    _, product_id = _seller_with_pending_product(client)
    _admin_signs_in(client)
    _reject_product(client, product_id)
    query("UPDATE users SET status = 'blocked' WHERE email = :email", email=SELLER_EMAIL)

    deliver_outbox_events()

    assert _letters_with_subject(sent_letters, "Товар на Donseller не прошёл проверку") == []


# Новые поля в «Проверке»: ссылка, направления, статус и ИНН у точки;
# страна-изготовитель, маркировка и направления точки у товара


def test_trade_point_card_shows_slug_categories_and_seller(client: TestClient) -> None:
    trade_point_id = _seller_with_pending_trade_point(client)
    _admin_signs_in(client)

    page = client.get(TRADE_POINT_QUEUE).text

    assert f"donseller.ru/{trade_point_slug(trade_point_id)}" in page
    assert "<dt>Направления</dt>" in page
    assert f"ИП · ИНН {TEST_INN_12_DIGITS}" in page


def test_product_card_shows_origin_marking_and_point_categories(client: TestClient) -> None:
    _seller_with_pending_product(client, has_marking_code="yes")
    _admin_signs_in(client)

    page = client.get(PRODUCT_QUEUE).text

    assert "<dt>Направления точки</dt>" in page
    assert "<dt>Страна-изготовитель</dt>" in page
    assert "продавец указал код «Честный знак»" in page


def test_changed_categories_are_shown_after_rejection(client: TestClient) -> None:
    trade_point_id = _seller_with_pending_trade_point(client)
    _admin_signs_in(client)
    _reject_trade_point(client, trade_point_id, reason="not_in_profile")
    _seller_signs_in(client)

    form = trade_point_form(
        slug=trade_point_slug(trade_point_id),
        category_ids=[category_id("Сантехника"), category_id("Строительство и ремонт")],
    )
    form["csrf_token"] = csrf_token_from(client, "/account/settings")
    client.post(f"/account/points/{trade_point_id}/edit", data=form)
    _admin_signs_in(client)

    assert "Изменилось: направления." in client.get(TRADE_POINT_QUEUE).text


# Решение, принятое до новых полей: в копии журнала их нет. Это не правка —
# «Изменилось» называет только то, что продавец действительно поменял
def test_old_decision_without_new_fields_shows_no_false_changes(client: TestClient) -> None:
    trade_point_id = _seller_with_pending_trade_point(client)
    _admin_signs_in(client)
    _reject_trade_point(client, trade_point_id, reason="misleading_info")
    query(
        "UPDATE moderation_decisions"
        " SET checked_content = checked_content - 'slug' - 'categories' - 'legal_status' - 'inn'"
    )
    _seller_signs_in(client)

    form = trade_point_form(slug=trade_point_slug(trade_point_id), address="ул. Артёма, 2")
    form["csrf_token"] = csrf_token_from(client, "/account/settings")
    client.post(f"/account/points/{trade_point_id}/edit", data=form)
    _admin_signs_in(client)

    assert "Изменилось: адрес." in client.get(TRADE_POINT_QUEUE).text
