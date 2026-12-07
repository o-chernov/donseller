import uuid
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

from app.core.templating import display_date
from conftest import (
    add_product,
    category_id,
    confirm_email,
    create_trade_point,
    csrf_token_from,
    find_input,
    log_out,
    parse_page,
    product_form,
    product_id_from,
    query,
    register,
    seller_with_approved_trade_point,
    trade_point_id_from,
)

# Товары точки: только у одобренной точки, сразу «на проверке», цена
# за единицу, правка с повторной проверкой текста, быстрые действия
# (наличие, скрытие, удаление), фильтр и порции по 50

OTHER_SELLER_EMAIL = "olga@example.com"


def _product(product_id: str) -> dict:
    return query(
        "SELECT name, search_key, price, price_unit, availability, is_hidden, moderation_status"
        " FROM products WHERE id = :id",
        id=uuid.UUID(product_id),
    )[0]


def _set_product_status(product_id: str, status: str) -> None:
    query(
        "UPDATE products SET moderation_status = :status WHERE id = :id",
        status=status,
        id=uuid.UUID(product_id),
    )


def _quick_action(
    client: TestClient,
    trade_point_id: str,
    product_id: str,
    action: str,
    value: str | None = None,
    **filters: str,
):
    data = {"csrf_token": csrf_token_from(client, "/account/settings"), **filters}
    if value is not None:
        data["value"] = value
    return client.post(
        f"/account/points/{trade_point_id}/products/{product_id}/{action}",
        data=data,
        follow_redirects=False,
    )


def _edit(client: TestClient, trade_point_id: str, product_id: str, **overrides: object):
    form = product_form(**overrides)
    form["csrf_token"] = csrf_token_from(client, "/account/settings")
    return client.post(
        f"/account/points/{trade_point_id}/products/{product_id}/edit",
        data=form,
        follow_redirects=False,
    )


# Строки товаров на странице точки (у частей строки классы product-row__…,
# поэтому считаем сами строки — элементы li)
def _rows(html: str) -> int:
    return html.count('<li class="product-row')


def test_products_wait_for_trade_point_approval(client: TestClient) -> None:
    register(client)
    confirm_email()
    trade_point_id = trade_point_id_from(create_trade_point(client))

    page = client.get(f"/account/points/{trade_point_id}/products/new")
    response = add_product(client, trade_point_id)

    assert "Точка ещё на проверке" in page.text
    assert response.status_code == 409
    assert query("SELECT id FROM products") == []


def test_new_product_waits_for_moderation(client: TestClient) -> None:
    trade_point_id = seller_with_approved_trade_point(client)

    response = add_product(client, trade_point_id)

    assert response.status_code == 303
    product_id = product_id_from(response)
    assert response.headers["location"] == (
        f"/account/points/{trade_point_id}?notice=product_created#product-{product_id}"
    )
    assert _product(product_id) == {
        "name": "Унитаз-компакт Cersanit Parva",
        "search_key": "унитаз-компакт cersanit parva",
        "price": Decimal("12500.00"),
        "price_unit": "piece",
        "availability": "in_stock",
        "is_hidden": False,
        "moderation_status": "pending",
    }
    page = client.get(response.headers["location"]).text
    assert "Товар добавлен и отправлен на проверку" in page
    # Штучный товар — без «/шт.», разряды через неразрывный пробел
    assert "12 500 ₽<" in page
    assert "На проверке" in page


def test_price_per_unit_is_shown(client: TestClient) -> None:
    trade_point_id = seller_with_approved_trade_point(client)
    add_product(
        client,
        trade_point_id,
        name="Помидоры розовые",
        category_id=category_id("Продукты питания"),
        price="180,50",
        price_unit="kilogram",
    )

    page = client.get(f"/account/points/{trade_point_id}").text

    assert "180,50 ₽/кг" in page


@pytest.mark.parametrize("price", ["0", "abc", "1,234", "100000000"])
def test_wrong_price_is_explained(client: TestClient, price: str) -> None:
    trade_point_id = seller_with_approved_trade_point(client)

    response = add_product(client, trade_point_id, price=price)

    assert response.status_code == 400
    assert "Цена — число от 0,01" in response.text
    assert query("SELECT id FROM products") == []


def test_unknown_category_is_rejected(client: TestClient) -> None:
    trade_point_id = seller_with_approved_trade_point(client)

    response = add_product(client, trade_point_id, category_id=str(uuid.uuid4()))

    assert response.status_code == 400
    assert "Выберите категорию из списка" in response.text


def test_price_change_keeps_approval_and_name_change_does_not(client: TestClient) -> None:
    trade_point_id = seller_with_approved_trade_point(client)
    product_id = product_id_from(add_product(client, trade_point_id))
    _set_product_status(product_id, "approved")

    saved = _edit(client, trade_point_id, product_id, price="11 900", availability="out_of_stock")
    assert saved.headers["location"] == (
        f"/account/points/{trade_point_id}?notice=product_saved#product-{product_id}"
    )
    assert _product(product_id)["moderation_status"] == "approved"
    assert _product(product_id)["price"] == Decimal("11900.00")

    resubmitted = _edit(client, trade_point_id, product_id, name="Унитаз подвесной Cersanit")
    assert resubmitted.headers["location"] == (
        f"/account/points/{trade_point_id}?notice=product_resubmitted#product-{product_id}"
    )
    assert _product(product_id)["moderation_status"] == "pending"


def test_edit_form_is_filled_from_product(client: TestClient) -> None:
    trade_point_id = seller_with_approved_trade_point(client)
    product_id = product_id_from(add_product(client, trade_point_id, price="1 200,50"))

    page = parse_page(client.get(f"/account/points/{trade_point_id}/products/{product_id}/edit").text)

    fields = {field.get("name"): field for field in page.inputs if field.get("type") != "radio"}
    assert fields["name"]["value"] == "Унитаз-компакт Cersanit Parva"
    assert fields["price"]["value"] == "1200,50"


def test_availability_and_visibility_change_without_moderation(client: TestClient) -> None:
    trade_point_id = seller_with_approved_trade_point(client)
    product_id = product_id_from(add_product(client, trade_point_id))
    _set_product_status(product_id, "approved")

    out_of_stock = _quick_action(
        client, trade_point_id, product_id, "availability", "out_of_stock", q="унитаз"
    )
    hidden = _quick_action(client, trade_point_id, product_id, "visibility", "hidden")

    # Назад — к тому же списку с тем же фильтром и к строке товара
    assert out_of_stock.headers["location"] == (
        f"/account/points/{trade_point_id}?q=%D1%83%D0%BD%D0%B8%D1%82%D0%B0%D0%B7#product-{product_id}"
    )
    assert hidden.status_code == 303
    product = _product(product_id)
    assert product["availability"] == "out_of_stock"
    assert product["is_hidden"] is True
    assert product["moderation_status"] == "approved"
    assert "Скрыт от покупателей</span>" in client.get(f"/account/points/{trade_point_id}").text

    _quick_action(client, trade_point_id, product_id, "visibility", "shown")
    assert _product(product_id)["is_hidden"] is False


# Скрытый товар в очередь проверки не попадает — значок об этом и говорит.
# Показали покупателям — снова «На проверке»
def test_hidden_product_shows_paused_moderation(client: TestClient) -> None:
    trade_point_id = seller_with_approved_trade_point(client)
    product_id = product_id_from(add_product(client, trade_point_id))

    _quick_action(client, trade_point_id, product_id, "visibility", "hidden")
    hidden = client.get(f"/account/points/{trade_point_id}").text
    _quick_action(client, trade_point_id, product_id, "visibility", "shown")
    shown = client.get(f"/account/points/{trade_point_id}").text
    _set_product_status(product_id, "approved")
    _quick_action(client, trade_point_id, product_id, "visibility", "hidden")
    approved = client.get(f"/account/points/{trade_point_id}").text

    assert 'status-badge--paused">Проверка на паузе</span>' in hidden
    assert "Скрытые товары не проверяем" in hidden
    assert 'status-badge--pending">На проверке</span>' not in hidden
    assert 'status-badge--pending">На проверке</span>' in shown
    assert "Проверка на паузе" not in shown
    # Одобренному скрытому проверка не нужна
    assert 'status-badge--approved">Одобрен</span>' in approved
    assert "Проверка на паузе" not in approved


def test_wrong_quick_action_value_is_explained(client: TestClient) -> None:
    trade_point_id = seller_with_approved_trade_point(client)
    product_id = product_id_from(add_product(client, trade_point_id))

    response = _quick_action(client, trade_point_id, product_id, "availability", "maybe")

    assert response.status_code == 400
    assert "Выберите, есть ли товар в наличии" in response.text
    assert _product(product_id)["availability"] == "in_stock"


def test_product_is_deleted_once(client: TestClient) -> None:
    trade_point_id = seller_with_approved_trade_point(client)
    product_id = product_id_from(add_product(client, trade_point_id))

    deleted = _quick_action(client, trade_point_id, product_id, "delete")
    repeated = _quick_action(client, trade_point_id, product_id, "delete")

    assert deleted.headers["location"] == f"/account/points/{trade_point_id}?notice=product_deleted"
    assert repeated.headers["location"] == f"/account/points/{trade_point_id}"
    assert query("SELECT id FROM products") == []
    assert "Товар удалён" in client.get(deleted.headers["location"]).text


# Окно удаления сначала предлагает варианты мягче — только те, что ещё не стоят
def test_delete_dialog_offers_softer_choices(client: TestClient) -> None:
    trade_point_id = seller_with_approved_trade_point(client)
    product_id = product_id_from(add_product(client, trade_point_id))
    product_path = f"/account/points/{trade_point_id}/products/{product_id}"

    page = parse_page(client.get(f"/account/points/{trade_point_id}").text)
    actions = [form.get("action") for form in page.forms]
    assert actions.count(f"{product_path}/availability") == 2
    assert actions.count(f"{product_path}/visibility") == 2
    assert f"{product_path}/delete" in actions

    _quick_action(client, trade_point_id, product_id, "availability", "out_of_stock")
    _quick_action(client, trade_point_id, product_id, "visibility", "hidden")
    page = parse_page(client.get(f"/account/points/{trade_point_id}").text)
    actions = [form.get("action") for form in page.forms]
    assert actions.count(f"{product_path}/availability") == 1
    assert actions.count(f"{product_path}/visibility") == 1


def test_other_sellers_products_are_not_found(client: TestClient) -> None:
    trade_point_id = seller_with_approved_trade_point(client)
    product_id = product_id_from(add_product(client, trade_point_id))
    log_out(client)
    other_trade_point_id = seller_with_approved_trade_point(client, email=OTHER_SELLER_EMAIL)

    responses = [
        client.get(f"/account/points/{trade_point_id}/products/{product_id}/edit"),
        # Чужой товар через свою точку
        client.get(f"/account/points/{other_trade_point_id}/products/{product_id}/edit"),
        _quick_action(client, other_trade_point_id, product_id, "availability", "out_of_stock"),
        _quick_action(client, trade_point_id, product_id, "delete"),
        add_product(client, trade_point_id),
    ]

    for response in responses:
        assert response.status_code == 404
    assert _product(product_id)["availability"] == "in_stock"
    assert len(query("SELECT id FROM products")) == 1


def test_search_ignores_case_and_yo(client: TestClient) -> None:
    trade_point_id = seller_with_approved_trade_point(client)
    add_product(client, trade_point_id, name="Ёлочная гирлянда", category_id=category_id("Дом и быт"))
    add_product(client, trade_point_id)

    page = client.get(f"/account/points/{trade_point_id}?q=ЕЛОЧНАЯ").text
    nothing = client.get(f"/account/points/{trade_point_id}?q=100%25").text

    assert _rows(page) == 1
    assert "Ёлочная гирлянда" in page
    # «%» ищется как обычный символ, а не как «что угодно»
    assert _rows(nothing) == 0
    assert "Ничего не нашлось" in nothing


def test_filters_by_category_availability_moderation_and_visibility(client: TestClient) -> None:
    trade_point_id = seller_with_approved_trade_point(client)
    toilet_id = product_id_from(add_product(client, trade_point_id))
    garland_id = product_id_from(
        add_product(client, trade_point_id, name="Гирлянда", category_id=category_id("Дом и быт"))
    )
    _set_product_status(toilet_id, "approved")
    _quick_action(client, trade_point_id, garland_id, "availability", "out_of_stock")
    _quick_action(client, trade_point_id, garland_id, "visibility", "hidden")

    # Ссылки на правку товаров в списке, по одной на товар (в строке их две:
    # название и «Изменить»)
    def names(query_string: str) -> list[str]:
        page = parse_page(client.get(f"/account/points/{trade_point_id}?{query_string}").text)
        links = [link for link in page.links if link and link.endswith("/edit") and "/products/" in link]
        return list(dict.fromkeys(links))

    assert len(names("")) == 2
    assert names(f"category={category_id('Дом и быт')}") == [
        f"/account/points/{trade_point_id}/products/{garland_id}/edit"
    ]
    assert names("availability=in_stock") == [f"/account/points/{trade_point_id}/products/{toilet_id}/edit"]
    assert names("moderation=approved") == [f"/account/points/{trade_point_id}/products/{toilet_id}/edit"]
    assert names("visibility=hidden") == [f"/account/points/{trade_point_id}/products/{garland_id}/edit"]
    # Неизвестное значение фильтра — «все»
    assert len(names("availability=whatever")) == 2


def test_list_grows_by_fifty(client: TestClient) -> None:
    trade_point_id = seller_with_approved_trade_point(client)
    query(
        "INSERT INTO products (id, trade_point_id, category_id, name, search_key, price, price_unit,"
        " availability, is_hidden, condition, has_marking_code, moderation_status,"
        " moderation_requested_at, created_at, updated_at)"
        " SELECT gen_random_uuid(), :trade_point_id, :category_id, 'Товар ' || n, 'товар ' || n, 100,"
        " 'piece', 'in_stock', false, 'new', false, 'pending', now(),"
        " now() - n * interval '1 minute', now()"
        " FROM generate_series(1, 51) AS n",
        trade_point_id=uuid.UUID(trade_point_id),
        category_id=uuid.UUID(category_id()),
    )

    first = client.get(f"/account/points/{trade_point_id}").text
    second = client.get(f"/account/points/{trade_point_id}?shown=100").text

    assert _rows(first) == 50
    assert f'href="/account/points/{trade_point_id}?shown=100#row-51"' in first
    assert _rows(second) == 51
    assert "Показать ещё" not in second


def test_quick_actions_require_csrf_token(client: TestClient) -> None:
    trade_point_id = seller_with_approved_trade_point(client)
    product_id = product_id_from(add_product(client, trade_point_id))

    response = client.post(
        f"/account/points/{trade_point_id}/products/{product_id}/availability",
        data={"value": "out_of_stock"},
        follow_redirects=False,
    )

    assert response.status_code == 403
    assert "Страница устарела" in response.text
    assert _product(product_id)["availability"] == "in_stock"


# Быстрые действия без перезагрузки: формы помечены для toggle-form.js,
# скрипты подключены файлами и отдаются сервером
def test_quick_action_forms_work_with_and_without_javascript(client: TestClient) -> None:
    trade_point_id = seller_with_approved_trade_point(client)
    add_product(client, trade_point_id)

    page = client.get(f"/account/points/{trade_point_id}").text
    parsed = parse_page(page)

    assert f'data-success-path="/account/points/{trade_point_id}"' in page
    assert "data-toggle-form=" in page
    for script in ("toggle-form.js", "filter-auto-submit.js"):
        assert any(src and src.endswith(f"/static/js/{script}") for src in parsed.scripts)
        assert client.get(f"/static/js/{script}").status_code == 200
    for script in ("opening-hours.js", "trade-point-kind.js"):
        assert client.get(f"/static/js/{script}").status_code == 200


# Новые поля товара: состояние (только новые), обязательное описание,
# отметка маркировки. Строка товара: начало описания, дата изменения,
# понятная кнопка скрытия


def test_product_form_offers_new_and_used(client: TestClient) -> None:
    trade_point_id = seller_with_approved_trade_point(client)

    html = client.get(f"/account/points/{trade_point_id}/products/new").text
    conditions = [
        field for field in parse_page(html).inputs if field.get("name") == "condition"
    ]

    # «Новый» выбран заранее, «Б/у» — с объяснением вместо кнопки
    assert [field["value"] for field in conditions] == ["new", "used"]
    assert "checked" in conditions[0]
    assert "checked" not in conditions[1]
    assert "data-blocked-choice" in conditions[1]
    assert "Тип товара, бренд и модель" in html
    assert "Страна-изготовитель" in html
    assert "Бренд или производитель" not in html
    assert "На товаре есть код маркировки «Честный знак»" in html


def test_used_product_is_not_added(client: TestClient) -> None:
    trade_point_id = seller_with_approved_trade_point(client)

    response = add_product(client, trade_point_id, condition="used")

    assert response.status_code == 400
    assert "Сейчас на Donseller можно продавать только новые товары" in response.text
    assert "можно добавлять только новые товары" in response.text
    assert query("SELECT id FROM products") == []


def test_product_description_is_required(client: TestClient) -> None:
    trade_point_id = seller_with_approved_trade_point(client)

    response = add_product(client, trade_point_id, description="Новый")

    assert response.status_code == 400
    assert "Опишите товар: от 20 до 3000 символов" in response.text
    assert query("SELECT id FROM products") == []


def test_marking_is_saved_and_changes_without_moderation(client: TestClient) -> None:
    trade_point_id = seller_with_approved_trade_point(client)
    product_id = product_id_from(add_product(client, trade_point_id, has_marking_code="yes"))
    _set_product_status(product_id, "approved")
    edit_page = parse_page(
        client.get(f"/account/points/{trade_point_id}/products/{product_id}/edit").text
    )

    # Галочку сняли: форма без поля has_marking_code
    response = _edit(client, trade_point_id, product_id)

    assert "checked" in find_input(edit_page, "has_marking_code")
    assert response.headers["location"] == (
        f"/account/points/{trade_point_id}?notice=product_saved#product-{product_id}"
    )
    assert query("SELECT condition, has_marking_code, moderation_status FROM products") == [
        {"condition": "new", "has_marking_code": False, "moderation_status": "approved"}
    ]


def test_product_row_shows_description_date_and_clear_hide_button(client: TestClient) -> None:
    trade_point_id = seller_with_approved_trade_point(client)
    add_product(
        client,
        trade_point_id,
        description="Сиденье с микролифтом, выпуск в стену. " + "Подробности комплектации. " * 30,
    )
    [product] = query("SELECT updated_at FROM products")

    html = client.get(f"/account/points/{trade_point_id}").text
    description = html.split('<p class="product-row__description">')[1].split("</p>")[0]
    page = parse_page(html)

    # Начало описания: в HTML — не больше 300 символов, дальше — многоточие
    assert description.startswith("Сиденье с микролифтом, выпуск в стену.")
    assert len(description) <= 300
    assert description.endswith("…")
    assert f"Изменён {display_date(product['updated_at'])}" in html
    # Понятно, от кого скрыт товар: и в подписи, и в подсказке при наведении
    assert "Скрыть от покупателей" in html
    assert any(
        (button.get("title") or "").startswith("Покупатели не увидят товар")
        for button in page.buttons
    )
    assert "Видят покупатели" in html
    assert "Скрыты от покупателей" in html
