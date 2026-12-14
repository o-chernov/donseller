from datetime import UTC, date, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from app.core.settings import settings
from app.core.templating import DISPLAY_TIMEZONE, display_long_date
from campaign_steps import (
    active_seller,
    insert_campaign,
    insert_run,
    run_award_pass,
    set_activity_threshold,
    set_city_stage,
    sign_in_admin,
)
from conftest import log_out, parse_page, query, register

# Лендинг города donseller.ru/<адрес>, главная и «Стать продавцом»

LANDING = "/donetsk"


def _meta(html: str, attribute: str, value: str) -> str | None:
    page = parse_page(html)
    return next(
        (meta.get("content") for meta in page.metas if meta.get(attribute) == value), None
    )


def test_connected_city_landing_is_public(client: TestClient) -> None:
    response = client.get(LANDING)

    assert response.status_code == 200
    html = response.text
    assert "<title>Donseller в Донецке — местные магазины и рынки</title>" in html
    assert f'<link rel="canonical" href="{settings.FRONTEND_URL}/donetsk" />' in html
    assert _meta(html, "property", "og:url") == f"{settings.FRONTEND_URL}/donetsk"
    assert _meta(html, "name", "robots") is None
    assert "Скоро открытие" in html
    assert "Без комиссии с продаж" in html
    assert "/register?role=seller" in parse_page(html).links
    assert "Видите только вы" not in html


# Телефон сам пишет первую букву заглавной: страница та же, главный адрес —
# строчными
def test_address_with_capital_letter_shows_the_same_landing(client: TestClient) -> None:
    response = client.get("/Donetsk")

    assert response.status_code == 200
    assert f'<link rel="canonical" href="{settings.FRONTEND_URL}/donetsk" />' in response.text


@pytest.mark.parametrize("role", [None, "seller", "buyer"])
def test_soon_city_landing_is_not_found(client: TestClient, role: str | None) -> None:
    if role:
        register(client, role=role)

    response = client.get("/gorlovka")

    assert response.status_code == 404
    assert "Такой страницы нет" in response.text
    assert _meta(response.text, "name", "robots") == "noindex"


# Админ смотрит лендинг города из «Скоро» заранее: с пометкой, без поиска
# и без кэша браузера
def test_admin_previews_soon_city_landing(client: TestClient) -> None:
    sign_in_admin(client)

    response = client.get("/gorlovka")

    assert response.status_code == 200
    assert "Видите только вы: Donseller в Горловке ещё не работает" in response.text
    assert _meta(response.text, "name", "robots") == "noindex"
    assert response.headers["cache-control"] == "private, no-store"


# Нет такого города, NUL, кириллица, точка — «не найдено», а не ошибка 500
@pytest.mark.parametrize(
    "path",
    ["/no-such-city", "/gorod%00", "/%D0%B3%D0%BE%D1%80%D0%BB%D0%BE%D0%B2%D0%BA%D0%B0", "/a.b"],
)
def test_unknown_address_is_not_found(client: TestClient, path: str) -> None:
    response = client.get(path)

    assert response.status_code == 404
    assert _meta(response.text, "name", "robots") == "noindex"


# Лендинг ловит любое слово на корне, но разделы сайта срабатывают раньше
def test_site_sections_and_health_are_not_landings(client: TestClient) -> None:
    assert client.get("/health").json() == {"status": "ok"}
    assert "Вход" in client.get("/login").text
    assert client.get("/privacy").status_code == 200


def test_landing_buttons_depend_on_role(client: TestClient) -> None:
    register(client, role="seller")
    seller_page = parse_page(client.get(LANDING).text)
    assert "/account/points" in seller_page.links
    assert "/register?role=seller" not in seller_page.links

    log_out(client)
    register(client, email="buyer@example.com", role="buyer")
    buyer_html = client.get(LANDING).text
    assert "зарегистрируйте отдельный аккаунт продавца" in buyer_html
    assert "/register?role=seller" not in parse_page(buyer_html).links

    # Админу кнопка продавца не нужна
    sign_in_admin(client)
    admin_links = parse_page(client.get(LANDING).text).links
    assert "/register?role=seller" not in admin_links
    assert "/account/points" not in admin_links


@pytest.mark.parametrize(("path", "status"), [(LANDING, 200), ("/unknown-city", 404)])
def test_personalized_landing_cannot_be_cached(client: TestClient, path: str, status: int) -> None:
    register(client, role="seller")

    response = client.get(path)

    assert response.status_code == status
    assert any(field.get("name") == "csrf_token" for field in parse_page(response.text).inputs)
    assert response.headers["cache-control"] == "private, no-store"


def test_landing_shows_links_and_future_opening_date(client: TestClient) -> None:
    opening = datetime.now(DISPLAY_TIMEZONE).date() + timedelta(days=30)
    query(
        "UPDATE cities SET opening_date = :opening, vk_url = 'https://vk.com/donseller_donetsk',"
        " max_url = 'https://max.ru/donseller_donetsk' WHERE name = 'Донецк'",
        opening=opening,
    )

    html = client.get(LANDING).text

    assert f"Открытие {display_long_date(opening)}" in html
    links = parse_page(html).links
    assert "https://vk.com/donseller_donetsk" in links
    assert "https://max.ru/donseller_donetsk" in links


def test_past_opening_date_is_not_shown(client: TestClient) -> None:
    query("UPDATE cities SET opening_date = '2026-01-01' WHERE name = 'Донецк'")

    html = client.get(LANDING).text

    assert "Скоро открытие" in html
    assert "Открытие 1 января 2026" not in html
    assert "Группа ВКонтакте" not in html


def test_running_campaign_shows_free_places_and_award(client: TestClient) -> None:
    insert_run(insert_campaign(extra_benefits="Скидка на Pro навсегда"), {None: 50})

    html = client.get(LANDING).text

    assert "Акция «Среди первых»" in html
    assert "Свободно мест: 50 из 50" in html
    assert "набрала 5 товаров с фото в своём направлении" in html
    assert "На один ИНН — одно место" in html
    assert "Pro бесплатно на 12 месяцев с дня открытия Donseller в Донецке" in html
    assert "значок «Среди первых» у вашей точки" in html
    assert "Скидка на Pro навсегда" in html


# Места по направлениям: остаток по каждому, а не общий
def test_split_places_show_each_direction(client: TestClient) -> None:
    insert_run(insert_campaign(), {"Сантехника": 3, None: 2})

    html = client.get(LANDING).text

    assert "Сантехника: свободно 3 из 3" in html
    assert "Любое направление: свободно 2 из 2" in html
    assert "Свободно мест: 5 из 5" not in html


def test_all_taken_places_are_shown(client: TestClient) -> None:
    set_activity_threshold(1)
    insert_run(insert_campaign(), {None: 1})
    active_seller(client, "ivan@example.com", 1)
    assert run_award_pass() == 1

    assert "Все места заняты: 1 из 1" in client.get(LANDING).text


# Пояснение к паузе — как текст: вставить в страницу разметку нельзя
def test_paused_campaign_shows_escaped_note(client: TestClient) -> None:
    insert_run(insert_campaign(), {None: 5})
    query(
        "UPDATE seller_campaign_runs SET paused_at = now(), pause_note = :note",
        note="<script>alert(1)</script> Продолжим 15 января",
    )

    html = client.get(LANDING).text

    assert "Раздача мест приостановлена" in html
    assert "&lt;script&gt;alert(1)&lt;/script&gt; Продолжим 15 января" in html
    assert "<script>alert(1)</script>" not in html


def test_prepared_and_finished_campaigns_are_hidden(client: TestClient) -> None:
    insert_run(insert_campaign("Мебельный месяц"), {"Мебель": 10}, started=False)
    insert_run(insert_campaign("Прошлая акция"), {None: 3})
    query(
        "UPDATE seller_campaign_runs SET finished_at = now() WHERE campaign_id ="
        " (SELECT id FROM seller_campaigns WHERE title = 'Прошлая акция')"
    )

    html = client.get(LANDING).text
    assert "Мебельный месяц" not in html
    assert "Прошлая акция" not in html

    # Админ видит подготовленную — с пометкой
    sign_in_admin(client)
    response = client.get(LANDING)
    assert "Раздача мест «Мебельный месяц» ещё не началась — этот блок видите только вы" in (
        response.text
    )
    assert "Прошлая акция" not in response.text
    assert response.headers["cache-control"] == "private, no-store"


# Главная: подключённых городов нет — приветствие, один — его лендинг,
# несколько — список
def test_home_without_connected_cities_is_greeting(client: TestClient) -> None:
    set_city_stage("soon")

    response = client.get("/")

    assert response.status_code == 200
    assert {"/register", "/login"} <= set(parse_page(response.text).links)


def test_home_leads_to_the_only_connected_city(client: TestClient) -> None:
    response = client.get("/", follow_redirects=False)

    assert response.status_code == 302
    assert response.headers["location"] == "/donetsk"


def test_home_lists_connected_cities(client: TestClient) -> None:
    set_city_stage("recruiting", "Горловка")

    response = client.get("/")

    assert response.status_code == 200
    links = parse_page(response.text).links
    assert "/donetsk" in links
    assert "/gorlovka" in links
    assert "Выберите город" in response.text


def test_become_seller_link_preselects_the_role(client: TestClient) -> None:
    assert _checked_roles(client, "/register?role=seller") == ["seller"]
    assert _checked_roles(client, "/register") == []
    # Роль, которую самому не выбрать, не отмечается
    assert _checked_roles(client, "/register?role=admin") == []


def _checked_roles(client: TestClient, path: str) -> list[str | None]:
    page = parse_page(client.get(path).text)
    return [
        field.get("value")
        for field in page.inputs
        if field.get("name") == "role" and "checked" in field
    ]


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (date(2027, 2, 1), "1 февраля 2027"),
        (date(2026, 12, 31), "31 декабря 2026"),
        # Время в UTC — день по Москве
        (datetime(2026, 12, 31, 22, 0, tzinfo=UTC), "1 января 2027"),
    ],
)
def test_long_date_is_in_words(value: date, expected: str) -> None:
    assert display_long_date(value) == expected
