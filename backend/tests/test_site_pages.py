from fastapi.testclient import TestClient

from conftest import find_input, has_post_form, parse_page, register

# Страницы сайта: ссылки, поля форм, закрытый кабинет, статика


def test_home_page_links_to_register_login_and_privacy(client: TestClient) -> None:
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


def test_account_page_sends_guest_to_login(client: TestClient) -> None:
    response = client.get("/account", follow_redirects=False)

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


def test_signed_in_user_is_sent_from_login_and_register_to_account(client: TestClient) -> None:
    register(client)

    for path in ("/login", "/register", "/password-reset"):
        response = client.get(path, follow_redirects=False)
        assert response.status_code == 303
        assert response.headers["location"] == "/account"


def test_privacy_page_shows_policy_edition(client: TestClient) -> None:
    response = client.get("/privacy")

    assert response.status_code == 200
    assert "Редакция от 02.12.2026" in response.text
    assert "[" not in response.text


def test_static_files_are_served(client: TestClient) -> None:
    assert client.get("/static/css/site.css").status_code == 200
    assert client.get("/static/img/logo-mark.svg").status_code == 200
