import re
import uuid
from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

from campaign_steps import (
    approved_seller,
    fake_inn,
    insert_campaign,
    insert_run,
    set_city_stage,
    sign_in_admin,
    sign_in_seller,
)
from conftest import (
    add_product,
    city_id,
    confirm_email,
    create_trade_point,
    csrf_token_from,
    parse_page,
    query,
    register,
    trade_point_form,
    trade_point_id_from,
    trade_point_slug,
)

# Города: этапы, дата и ссылки, ожидание точек в неподключённом городе,
# доступ к разделам админа «Города», «Акции» и «Каталог»

CITIES = "/account/cities"


def _city_path(name: str = "Горловка") -> str:
    return f"{CITIES}/{city_id(name)}"


def _stage(name: str) -> str:
    return query("SELECT stage FROM cities WHERE name = :name", name=name)[0]["stage"]


def _post(client: TestClient, path: str, **fields: object):
    data = {"csrf_token": csrf_token_from(client, "/account/settings"), **fields}
    return client.post(path, data=data, follow_redirects=False)


def _input_value(html: str, name: str) -> str | None:
    page = parse_page(html)
    return next(field.get("value") for field in page.inputs if field.get("name") == name)


# Каждое действие разделов «Города», «Акции» и «Каталог»: адрес и поля формы
def _admin_actions() -> list[tuple[str, dict[str, object]]]:
    campaign_id = insert_campaign()
    run_id = insert_run(campaign_id, {None: 5}, started=False)
    city_path = _city_path("Донецк")
    run_path = f"{city_path}/campaigns/{run_id}"
    return [
        (f"{city_path}/stage", {"stage": "soon"}),
        (f"{city_path}/details", {"opening_date": "2027-02-01"}),
        (f"{_city_path()}/campaigns", {"campaign_id": campaign_id, "places_any": "5"}),
        (f"{run_path}/places", {"places_any": "7"}),
        (f"{run_path}/start", {}),
        (f"{run_path}/pause", {"note": "Пауза"}),
        (f"{run_path}/pause-note", {"note": "Новое пояснение"}),
        (f"{run_path}/continue", {}),
        (f"{run_path}/finish", {}),
        (f"{run_path}/remove", {}),
        ("/account/cities/campaigns/new", {"title": "Проба", "badge_hint": "Подсказка"}),
        (f"/account/cities/campaigns/{campaign_id}", {"title": "Проба", "badge_hint": "Подсказка"}),
        (f"/account/cities/campaigns/{campaign_id}/delete", {"confirm_title": "Среди первых"}),
        ("/account/catalog", {}),
    ]


# Что меняют действия: этапы, даты, акции и места, пороги — снимок для сравнения
def _admin_state() -> list:
    return [
        query("SELECT name, stage, opening_date FROM cities ORDER BY name"),
        query("SELECT title, pro_months FROM seller_campaigns ORDER BY title"),
        query(
            "SELECT city_id, started_at, paused_at, finished_at FROM seller_campaign_runs"
            " ORDER BY id"
        ),
        query("SELECT places_count FROM seller_campaign_places ORDER BY id"),
        query("SELECT activity_threshold FROM product_categories ORDER BY name"),
    ]


@pytest.mark.parametrize("role", ["seller", "buyer"])
def test_only_admin_opens_city_sections(client: TestClient, role: str) -> None:
    register(client, role=role)

    for path in (CITIES, _city_path(), f"{CITIES}/campaigns", "/account/catalog"):
        response = client.get(path, follow_redirects=False)
        assert response.status_code == 303
        assert response.headers["location"] == "/account"


def test_guest_is_sent_to_login(client: TestClient) -> None:
    response = client.get(CITIES, follow_redirects=False)

    assert response.headers["location"] == "/login"


def test_seller_cannot_use_admin_actions(client: TestClient) -> None:
    actions = _admin_actions()
    register(client)
    before = _admin_state()

    for path, fields in actions:
        response = _post(client, path, **fields)
        assert response.status_code == 303, path
        assert response.headers["location"] == "/account", path

    assert _admin_state() == before


def test_admin_actions_require_csrf_token(client: TestClient) -> None:
    actions = _admin_actions()
    sign_in_admin(client)
    before = _admin_state()

    for path, fields in actions:
        response = client.post(path, data=fields, follow_redirects=False)
        assert response.status_code == 403, path
        assert "Страница устарела" in response.text, path

    assert _admin_state() == before


def test_menu_has_cities_and_catalog_for_admin(client: TestClient) -> None:
    sign_in_admin(client)

    links = parse_page(client.get(CITIES).text).links

    assert (
        links.index("/account/moderation")
        < links.index(CITIES)
        < links.index("/account/catalog")
        < links.index("/account/settings")
    )


# Точка в городе из «Скоро» ждёт: в «Проверку» не попадает, админ видит
# число ждущих. «Начать набор» — и она в очереди
def test_point_in_soon_city_waits_until_recruiting(client: TestClient) -> None:
    register(client)
    confirm_email()
    create_trade_point(client, city_id=city_id("Горловка"))
    page = client.get("/account/points").text
    assert "Точка ждёт город: Donseller в Горловке ещё не работает" in page
    assert ">Ждёт город<" in page

    sign_in_admin(client)
    queue = client.get("/account/moderation").text
    assert 'Точки <span class="section-tabs__count">0</span>' in queue
    assert "Ещё 1 точка ждёт подключения города" in queue
    assert "Ждут подключения: 1 точка" in client.get(CITIES).text

    response = _post(client, f"{_city_path()}/stage", stage="recruiting")
    assert response.headers["location"] == f"{_city_path()}?notice=stage_changed"
    # Повтор — то же самое, без ошибки
    assert _post(client, f"{_city_path()}/stage", stage="recruiting").status_code == 303
    assert _stage("Горловка") == "recruiting"

    queue = client.get("/account/moderation").text
    assert 'Точки <span class="section-tabs__count">1</span>' in queue
    assert "ждёт подключения города" not in queue


def test_unknown_stage_is_rejected(client: TestClient) -> None:
    sign_in_admin(client)

    response = _post(client, f"{_city_path()}/stage", stage="open")

    assert response.status_code == 400
    assert "Не получилось сменить этап" in response.text
    assert _stage("Горловка") == "soon"


# Город вернули в «Скоро»: одобренная точка ждёт, товары не добавить
def test_approved_point_waits_when_city_is_back_to_soon(client: TestClient) -> None:
    trade_point_id = approved_seller(client, "ivan@example.com", 1)
    set_city_stage("soon")

    page = client.get(f"/account/points/{trade_point_id}").text
    assert "Точка ждёт город: покупатели увидят её, когда Donseller заработает в Донецке" in page
    assert "Добавлять товары можно будет, когда мы подключим город" in page
    assert "До каталога" not in page
    assert "Точка ждёт город" in client.get(f"/account/points/{trade_point_id}/products/new").text

    # Форму прислали со старой страницы: вместо формы — то же объяснение
    response = add_product(client, trade_point_id)
    assert response.status_code == 409
    assert "Точка ждёт город" in response.text
    assert query("SELECT count(*) AS count FROM products")[0]["count"] == 0


# Товар точки, которая ждёт город, в очередь не попадает: «Проверка на паузе»
def test_pending_product_of_waiting_point_is_paused(client: TestClient) -> None:
    trade_point_id = approved_seller(client, "ivan@example.com", 1)
    add_product(client, trade_point_id)
    set_city_stage("soon")

    page = client.get(f"/account/points/{trade_point_id}").text
    assert "Проверка на паузе" in page
    assert "Проверим, когда подключим город." in page

    sign_in_admin(client)
    products_queue = client.get("/account/moderation/products").text
    assert 'Товары <span class="section-tabs__count">0</span>' in products_queue


def test_city_details_are_saved_with_full_links(client: TestClient) -> None:
    sign_in_admin(client)

    response = _post(
        client,
        f"{_city_path()}/details",
        opening_date="2027-02-01",
        vk_url="vk.com/donseller_gorlovka",
        max_url="http://max.ru/donseller_gorlovka",
    )

    assert response.headers["location"] == f"{_city_path()}?notice=details_saved"
    row = query("SELECT opening_date, vk_url, max_url FROM cities WHERE name = 'Горловка'")[0]
    assert str(row["opening_date"]) == "2027-02-01"
    assert row["vk_url"] == "https://vk.com/donseller_gorlovka"
    assert row["max_url"] == "https://max.ru/donseller_gorlovka"
    assert _input_value(client.get(_city_path()).text, "vk_url") == row["vk_url"]

    # Пустые поля — даты и ссылок нет
    _post(client, f"{_city_path()}/details", opening_date="", vk_url="", max_url="")
    row = query("SELECT opening_date, vk_url, max_url FROM cities WHERE name = 'Горловка'")[0]
    assert row == {"opening_date": None, "vk_url": None, "max_url": None}


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        # Чужой сайт, похожий на VK: браузер открыл бы evil.com
        ("vk_url", "https://evil.com\\@vk.com/x", "Нужна ссылка на группу ВКонтакте"),
        ("vk_url", "https://vk.com.evil.com/x", "Нужна ссылка на группу ВКонтакте"),
        ("vk_url", "javascript:alert(1)//vk.com/x", "Нужна ссылка на группу ВКонтакте"),
        ("max_url", "https://max.ru", "Нужна ссылка на канал MAX"),
        ("opening_date", "1999-01-01", "Проверьте дату открытия"),
        ("opening_date", "1 февраля", "Проверьте дату открытия"),
    ],
)
def test_wrong_city_details_are_rejected(
    client: TestClient, field: str, value: str, message: str
) -> None:
    sign_in_admin(client)

    response = _post(client, f"{_city_path()}/details", **{field: value})

    assert response.status_code == 400
    assert message in response.text
    # Введённое возвращается в форму
    assert _input_value(response.text, field) == value
    assert query(f"SELECT {field} FROM cities WHERE name = 'Горловка'")[0][field] is None


# Подключённые сверху, за ними те, где ждут точки, остальные — по алфавиту
def test_city_list_puts_connected_and_waiting_first(client: TestClient) -> None:
    approved_seller(client, "ivan@example.com", 1, city="Енакиево")
    sign_in_admin(client)

    html = client.get(CITIES).text

    names = re.findall(r'<a class="city-row__name" href="[^"]+">([^<]+)</a>', html)
    assert names[:2] == ["Донецк", "Енакиево"]
    assert names[2:] == sorted(names[2:])
    assert len(names) == 24


def test_unknown_city_page_shows_the_list(client: TestClient) -> None:
    sign_in_admin(client)

    response = client.get(f"{CITIES}/not-a-city")

    assert response.status_code == 404
    assert "Такого города нет в списке" in response.text


# Пока подключён один город, он уже выбран в форме новой точки. Города —
# двумя группами
def test_point_form_groups_cities_and_preselects_the_only_connected(client: TestClient) -> None:
    register(client)
    confirm_email()

    html = client.get("/account/points/new").text
    assert '<optgroup label="Принимаем продавцов">' in html
    assert '<optgroup label="Скоро — точка подождёт">' in html
    assert f'<option value="{city_id()}" selected>Донецк</option>' in html

    set_city_stage("recruiting", "Горловка")
    html = client.get("/account/points/new").text
    assert " selected>Донецк" not in html
    assert '<option value="" selected disabled>Выберите город</option>' in html


@pytest.fixture(params=["Горловка", "Донецк"])
def destination_city(request: pytest.FixtureRequest) -> Iterator[str]:
    region_id, destination_id = uuid.uuid4(), uuid.uuid4()
    query("INSERT INTO regions (id, name) VALUES (:id, 'Тестовый регион')", id=region_id)
    try:
        query(
            "INSERT INTO cities (id, region_id, name, slug, prepositional_name, stage)"
            " VALUES (:id, :region, :name, 'test-city', 'в тестовом городе', 'recruiting')",
            id=destination_id, region=region_id, name=request.param,
        )
        yield str(destination_id)
    finally:
        query(
            "UPDATE trade_points SET city_id = (SELECT id FROM cities WHERE slug = 'donetsk')"
            " WHERE city_id = :id", id=destination_id,
        )
        query("DELETE FROM cities WHERE id = :id", id=destination_id)
        query("DELETE FROM regions WHERE id = :id", id=region_id)


# Смена города, в том числе на одноимённый, требует повторной проверки.
def test_city_change_is_shown_to_moderator(client: TestClient, destination_city: str) -> None:
    register(client)
    confirm_email()
    source_id = str(query("SELECT id FROM cities WHERE slug = 'donetsk'")[0]["id"])
    trade_point_id = trade_point_id_from(create_trade_point(client, city_id=source_id))
    sign_in_admin(client)
    requested_at = query("SELECT moderation_requested_at FROM trade_points")[0][
        "moderation_requested_at"
    ]
    _post(
        client,
        f"/account/moderation/trade-points/{trade_point_id}/approve",
        requested_at=requested_at.isoformat(),
        shown="50",
    )
    assert query("SELECT moderation_status FROM trade_points")[0]["moderation_status"] == (
        "approved"
    )

    sign_in_seller(client)
    form = trade_point_form(city_id=destination_city, slug=trade_point_slug(trade_point_id))
    form["csrf_token"] = csrf_token_from(client, "/account/settings")
    client.post(f"/account/points/{trade_point_id}/edit", data=form, follow_redirects=False)
    [point] = query("SELECT city_id, moderation_status FROM trade_points")
    assert str(point["city_id"]) == destination_city
    assert point["moderation_status"] == "pending"

    sign_in_admin(client)
    assert "Изменилось: город." in client.get("/account/moderation").text


def test_fake_inn_is_valid_and_distinct() -> None:
    assert fake_inn(1) != fake_inn(2)
    assert len(fake_inn(1)) == 12
