from collections.abc import Iterator
from html.parser import HTMLParser

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.modules.auth.dependencies import require_user

# Страницы сайта и закрытый кабинет. База не нужна: страницы её не читают


# Собирает со страницы атрибуты форм, полей, ссылок и meta-тегов
class PageParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.forms: list[dict[str, str | None]] = []
        self.inputs: list[dict[str, str | None]] = []
        self.links: list[str | None] = []
        self.metas: list[dict[str, str | None]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attributes = dict(attrs)
        if tag == "form":
            self.forms.append(attributes)
        elif tag == "input":
            self.inputs.append(attributes)
        elif tag == "a":
            self.links.append(attributes.get("href"))
        elif tag == "meta":
            self.metas.append(attributes)


def parse_page(html: str) -> PageParser:
    page = PageParser()
    page.feed(html)
    return page


def find_input(page: PageParser, name: str) -> dict[str, str | None]:
    return next(field for field in page.inputs if field.get("name") == name)


def has_post_form(page: PageParser, action: str) -> bool:
    return any(
        form.get("method") == "post" and form.get("action") == action
        for form in page.forms
    )


@pytest.fixture
def client() -> Iterator[TestClient]:
    with TestClient(app) as test_client:
        yield test_client


def test_home_page_links_to_register_login_and_privacy(client: TestClient) -> None:
    response = client.get("/")

    assert response.status_code == 200
    page = parse_page(response.text)
    assert {"/register", "/login", "/privacy"} <= set(page.links)


def test_login_page_has_email_and_password(client: TestClient) -> None:
    response = client.get("/login")

    assert response.status_code == 200
    page = parse_page(response.text)
    assert has_post_form(page, "/login")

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

    email = find_input(page, "email")
    assert email["type"] == "email"
    assert "required" in email

    # Пароль 8–128 символов, как в docs/principles.md
    password = find_input(page, "password")
    assert password["autocomplete"] == "new-password"
    assert password["minlength"] == "8"
    assert password["maxlength"] == "128"
    assert "required" in password

    # Роль: только продавец и покупатель, заранее не выбрана
    roles = [field for field in page.inputs if field.get("name") == "role"]
    assert [role["value"] for role in roles] == ["seller", "buyer"]
    assert all(role["type"] == "radio" and "required" in role for role in roles)
    assert not any("checked" in role for role in roles)

    # Согласие на обработку персональных данных: обязательно, заранее не отмечено
    consent = find_input(page, "personal_data_consent")
    assert consent["type"] == "checkbox"
    assert "required" in consent
    assert "checked" not in consent
    assert "/privacy" in page.links


def test_account_page_sends_guest_to_login(client: TestClient) -> None:
    response = client.get("/account", follow_redirects=False)

    assert response.status_code == 303
    assert response.headers["location"] == "/login"


def test_account_page_for_signed_in_user_is_private(client: TestClient) -> None:
    # Входа ещё нет: подменяем проверку, чтобы увидеть саму страницу кабинета
    app.dependency_overrides[require_user] = lambda: None
    try:
        response = client.get("/account")
    finally:
        app.dependency_overrides.pop(require_user)

    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    page = parse_page(response.text)
    assert {"name": "robots", "content": "noindex"} in page.metas
    assert has_post_form(page, "/logout")


def test_privacy_page_opens(client: TestClient) -> None:
    response = client.get("/privacy")

    assert response.status_code == 200
    assert "Политика обработки персональных данных" in response.text


def test_static_files_are_served(client: TestClient) -> None:
    assert client.get("/static/css/site.css").status_code == 200
    assert client.get("/static/img/logo-mark.svg").status_code == 200
