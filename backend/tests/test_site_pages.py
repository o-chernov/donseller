import pytest
from conftest import find_input, has_post_form, parse_page, query, register, sign_in_as
from fastapi.testclient import TestClient

from app.modules.auth.domain.user import UserRole
from app.modules.site.features.account.pages import ACCOUNT_MENU_BY_ROLE

# Страницы сайта: ссылки, поля форм, закрытый кабинет, статика

# Все разделы кабинета из всех модулей
ACCOUNT_PATHS = (
    "/account",
    "/account/points",
    "/account/messages",
    "/account/settings",
    "/account/users",
    "/account/moderation",
)
# Главная кабинета, которую рисует другой модуль: /account ведёт туда
HOME_REDIRECT_BY_ROLE = {"seller": "/account/points", "admin": "/account/users"}


# Пока ни один город не подключён, главная — приветствие (с городами — тесты
# в test_city_landing.py)
def test_home_page_links_to_register_login_and_privacy(client: TestClient) -> None:
    query("UPDATE cities SET stage = 'soon'")

    response = client.get("/")

    assert response.status_code == 200
    page = parse_page(response.text)
    assert {"/register", "/login", "/privacy"} <= set(page.links)


def test_login_page_has_email_password_and_csrf(client: TestClient) -> None:
    response = client.get("/login")

    assert response.status_code == 200
    page = parse_page(response.text)
    assert has_post_form(page, "/login")
    assert find_input(page, "csrf_token")["value"]
    assert "/password-reset" in page.links

    email = find_input(page, "email")
    assert email["type"] == "email"
    assert email["autocomplete"] == "username"
    assert "required" in email

    password = find_input(page, "password")
    assert password["type"] == "password"
    assert password["autocomplete"] == "current-password"
    assert "required" in password


def test_register_page_has_fields_roles_and_consent(client: TestClient) -> None:
    response = client.get("/register")

    assert response.status_code == 200
    page = parse_page(response.text)
    assert has_post_form(page, "/register")
    assert find_input(page, "csrf_token")["value"]

    # Пароль 8–128 символов, как в docs/principles.md
    password = find_input(page, "password")
    assert password["autocomplete"] == "new-password"
    assert password["minlength"] == "8"
    assert password["maxlength"] == "128"

    # Роль: только продавец и покупатель, заранее не выбрана
    roles = [field for field in page.inputs if field.get("name") == "role"]
    assert [role["value"] for role in roles] == ["seller", "buyer"]
    assert not any("checked" in role for role in roles)

    # Согласие на обработку персональных данных: обязательно, заранее не отмечено
    consent = find_input(page, "personal_data_consent")
    assert consent["type"] == "checkbox"
    assert "required" in consent
    assert "checked" not in consent
    assert "/privacy" in page.links


def test_password_fields_have_show_password_button(client: TestClient) -> None:
    for path in ("/login", "/register"):
        page = parse_page(client.get(path).text)

        toggle = next(button for button in page.buttons if "data-password-toggle" in button)
        assert toggle["type"] == "button"
        assert toggle["aria-controls"] == "password"
        assert toggle["aria-label"] == "Показать пароль"
        # Без JavaScript кнопки не видно: её показывает скрипт
        assert "hidden" in toggle
        assert any(src and src.endswith("/static/js/password-visibility.js") for src in page.scripts)


def test_show_password_script_is_served(client: TestClient) -> None:
    response = client.get("/static/js/password-visibility.js")

    assert response.status_code == 200
    assert "data-password-toggle" in response.text


@pytest.mark.parametrize("path", ACCOUNT_PATHS)
def test_account_pages_send_guest_to_login(client: TestClient, path: str) -> None:
    response = client.get(path, follow_redirects=False)

    assert response.status_code == 303
    assert response.headers["location"] == "/login"


def test_account_page_is_private_and_has_logout(client: TestClient) -> None:
    register(client)

    response = client.get("/account")

    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    page = parse_page(response.text)
    assert {"name": "robots", "content": "noindex"} in page.metas
    assert has_post_form(page, "/logout")
    assert "ivan@example.com" in response.text
    assert "Продавец" in response.text


# Главная кабинета и меню зависят от роли. У продавца главная — «Моя точка»,
# у админа — «Пользователи». /account в ссылках — это «Кабинет» в шапке сайта
@pytest.mark.parametrize(
    ("role", "home_title", "menu_paths"),
    [
        (
            "seller",
            "Моя точка",
            ("/account", "/account/points", "/account/messages", "/account/settings"),
        ),
        ("buyer", "Каталог", ("/account", "/account/messages", "/account/settings")),
        (
            "admin",
            "Пользователи",
            ("/account", "/account/users", "/account/moderation", "/account/settings"),
        ),
    ],
)
def test_account_home_and_menu_depend_on_role(
    client: TestClient, role: str, home_title: str, menu_paths: tuple[str, ...]
) -> None:
    sign_in_as(client, role)

    response = client.get("/account")

    assert response.status_code == 200
    assert f"<title>{home_title} — Donseller</title>" in response.text
    links = parse_page(response.text).links
    for path in ACCOUNT_PATHS:
        assert (path in links) == (path in menu_paths)


# Уведомление с /account (например, после повторного письма) доходит
# до «Моей точки» продавца
def test_seller_home_leads_to_trade_point_with_notice(client: TestClient) -> None:
    register(client)

    response = client.get("/account?notice=confirmation_sent", follow_redirects=False)

    assert response.status_code == 303
    assert response.headers["location"] == "/account/points?notice=confirmation_sent"
    assert "Отправляем письмо" in client.get(response.headers["location"]).text


def test_admin_home_leads_to_users_with_notice(client: TestClient) -> None:
    sign_in_as(client, "admin")

    response = client.get("/account?notice=password_changed", follow_redirects=False)

    assert response.status_code == 303
    assert response.headers["location"] == "/account/users?notice=password_changed"
    assert "Пароль изменён" in client.get(response.headers["location"]).text


# Меню совпадает с доступом: пункты меню открываются, чужие разделы — нет.
# Доступ проверяют зависимости auth у каждого адреса, меню — список в site
@pytest.mark.parametrize("role", ["seller", "buyer", "admin"])
def test_menu_matches_access(client: TestClient, role: str) -> None:
    sign_in_as(client, role)
    menu_paths = {section.path for section in ACCOUNT_MENU_BY_ROLE[UserRole(role)]}

    for path in ACCOUNT_PATHS:
        response = client.get(path, follow_redirects=False)
        if path == "/account" and role in HOME_REDIRECT_BY_ROLE:
            assert response.headers["location"] == HOME_REDIRECT_BY_ROLE[role]
        elif path in menu_paths:
            assert response.status_code == 200, path
        else:
            assert response.status_code == 303, path
            assert response.headers["location"] == "/account"


# Раздела нет в меню роли — сервер его не показывает, а ведёт на главную кабинета
def test_admin_is_sent_from_messages_to_account(client: TestClient) -> None:
    sign_in_as(client, "admin")

    response = client.get("/account/messages", follow_redirects=False)

    assert response.status_code == 303
    assert response.headers["location"] == "/account"


@pytest.mark.parametrize("role", ["seller", "buyer"])
def test_messages_are_open_to_seller_and_buyer(client: TestClient, role: str) -> None:
    sign_in_as(client, role)

    response = client.get("/account/messages", follow_redirects=False)

    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"


@pytest.mark.parametrize(
    ("role", "role_title"),
    [("seller", "Продавец"), ("buyer", "Покупатель"), ("admin", "Администратор")],
)
def test_settings_show_email_status_and_role(
    client: TestClient, role: str, role_title: str
) -> None:
    sign_in_as(client, role)

    response = client.get("/account/settings", follow_redirects=False)

    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    assert "ivan@example.com" in response.text
    assert "Не подтверждена" in response.text
    assert role_title in response.text


# Роль без меню сломала бы кабинет ошибкой 500
def test_every_role_has_account_menu() -> None:
    assert set(ACCOUNT_MENU_BY_ROLE) == set(UserRole)
    assert all(ACCOUNT_MENU_BY_ROLE.values())


def test_signed_in_user_is_sent_from_login_and_register_to_account(client: TestClient) -> None:
    register(client)

    for path in ("/login", "/register", "/password-reset"):
        response = client.get(path, follow_redirects=False)
        assert response.status_code == 303
        assert response.headers["location"] == "/account"


def test_privacy_page_shows_policy_edition(client: TestClient) -> None:
    response = client.get("/privacy")

    assert response.status_code == 200
    assert "Редакция от 26.12.2026" in response.text
    assert "не отзывает сохранённую прямую ссылку" in response.text
    assert "Загруженное фото доступно продавцу" in response.text
    assert "[" not in response.text


def test_static_files_are_served(client: TestClient) -> None:
    assert client.get("/static/css/site.css").status_code == 200
    assert client.get("/static/img/logo-mark.svg").status_code == 200


# После выпуска новая страница не показывается со старыми стилями: браузер
# хранит файл, но каждый раз уточняет, не изменился ли он
def test_static_files_are_revalidated(client: TestClient) -> None:
    first = client.get("/static/css/site.css")
    repeated = client.get("/static/css/site.css", headers={"If-None-Match": first.headers["etag"]})

    assert first.headers["cache-control"] == "no-cache"
    assert repeated.status_code == 304
    assert repeated.headers["cache-control"] == "no-cache"
    assert repeated.content == b""


# Скрипты-модули браузер выполнит, только если сервер назвал их JavaScript
def test_scripts_have_javascript_type(client: TestClient) -> None:
    for path in ("js/photo-uploader.js", "vendor/photoswipe-5.4.4/photoswipe.esm.min.js"):
        response = client.get(f"/static/{path}")
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/javascript")


# Политика: в поиске её нет (noindex), по ссылке открывается. Плашка
# говорит, что проект в разработке. Данные продавцов в ней названы
def test_privacy_page_is_not_indexed_and_names_seller_data(client: TestClient) -> None:
    response = client.get("/privacy")
    page = parse_page(response.text)

    assert response.status_code == 200
    assert {"name": "robots", "content": "noindex"} in page.metas
    assert "Donseller в разработке" in response.text
    assert "статус продавца (ИП, организация или самозанятый) и ИНН" in response.text
    # Фото: что это за данные, где лежат, сколько хранится убранное
    assert "фото точки и товаров, аватарка точки" in response.text
    assert "хранение фото (сервис Yandex Object Storage)" in response.text
    assert "уничтожается в течение 30 дней" in response.text
