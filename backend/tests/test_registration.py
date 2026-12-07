import pytest
from fastapi.testclient import TestClient

from conftest import (
    GOOD_PASSWORD,
    csrf_token_from,
    find_input,
    parse_page,
    query,
    register,
    set_cookie_headers,
)

# Регистрация: успех, ошибки полей, занятый email, CSRF, лимит по IP


def test_registration_creates_user_consent_event_and_session(client: TestClient) -> None:
    response = register(client, email="Ivan@Example.COM")

    assert response.status_code == 303
    assert response.headers["location"] == "/account"
    cookies = set_cookie_headers(response)
    session_cookie = next(cookie for cookie in cookies if cookie.startswith("__Host-session="))
    for attribute in ("HttpOnly", "Secure", "Path=/", "SameSite=lax"):
        assert attribute in session_cookie
    assert any(cookie.startswith("__Host-csrf=") for cookie in cookies)

    users = query("SELECT * FROM users")
    assert len(users) == 1
    user = users[0]
    assert user["email"] == "ivan@example.com"
    assert user["role"] == "seller"
    assert user["status"] == "active"
    assert user["is_email_verified"] is False
    # Argon2id с параметрами OWASP: 19 МиБ, 2 прохода, 1 поток
    assert user["password_hash"].startswith("$argon2id$v=19$m=19456,t=2,p=1$")

    consents = query("SELECT * FROM personal_data_consents")
    assert [consent["user_id"] for consent in consents] == [user["id"]]
    assert str(consents[0]["policy_edition"]) == "2026-12-07"

    events = query("SELECT * FROM outbox_events")
    assert [event["name"] for event in events] == ["auth.user_registered"]
    assert events[0]["payload"] == {"user_id": str(user["id"])}

    account = client.get("/account")
    assert account.status_code == 200
    assert "Подтвердите email" in account.text


def test_registration_shows_all_field_errors_and_keeps_email(client: TestClient) -> None:
    response = register(client, password="short", role="", consent=False)

    assert response.status_code == 400
    assert "Пароль короче 8 символов" in response.text
    assert "Выберите: продавец или покупатель" in response.text
    assert "Без согласия на обработку персональных данных" in response.text
    page = parse_page(response.text)
    assert find_input(page, "email")["value"] == "ivan@example.com"
    assert "value" not in find_input(page, "password")
    assert query("SELECT id FROM users") == []


def test_registration_rejects_common_password(client: TestClient) -> None:
    response = register(client, password="password123")

    assert response.status_code == 400
    assert "Пароль часто встречается и ненадёжен — придумайте немного сложнее" in response.text


def test_registration_rejects_password_with_email(client: TestClient) -> None:
    response = register(client, email="ivanpetrov@example.com", password="ivanpetrov-2026")

    assert response.status_code == 400
    assert "Пароль не должен содержать ваш email" in response.text


# Сам человек выбирает только продавца или покупателя. Роль admin назначают
# вручную: иначе админом стал бы любой, кто подделает форму
@pytest.mark.parametrize("role", ["admin", "superuser"])
def test_registration_accepts_only_seller_and_buyer(client: TestClient, role: str) -> None:
    response = register(client, role=role)

    assert response.status_code == 400
    assert "Выберите: продавец или покупатель" in response.text
    assert query("SELECT id FROM users") == []


def test_registration_rejects_taken_email_in_any_case(client: TestClient) -> None:
    register(client, email="ivan@example.com")
    client.cookies.clear()

    response = register(client, email="IVAN@example.com")

    assert response.status_code == 409
    assert "Этот email уже зарегистрирован" in response.text
    assert len(query("SELECT id FROM users")) == 1


def test_registration_without_csrf_token_is_rejected(client: TestClient) -> None:
    client.get("/register")
    response = client.post(
        "/register",
        data={
            "email": "ivan@example.com",
            "password": GOOD_PASSWORD,
            "role": "seller",
            "personal_data_consent": "yes",
        },
    )

    assert response.status_code == 403
    assert "Страница устарела" in response.text
    assert query("SELECT id FROM users") == []


def test_registration_from_foreign_site_is_rejected(client: TestClient) -> None:
    token = csrf_token_from(client, "/register")
    response = client.post(
        "/register",
        data={
            "email": "ivan@example.com",
            "password": GOOD_PASSWORD,
            "role": "seller",
            "personal_data_consent": "yes",
            "csrf_token": token,
        },
        headers={"Origin": "https://evil.example"},
    )

    assert response.status_code == 403
    assert query("SELECT id FROM users") == []


def _registration_form(token: str | None) -> dict[str, str]:
    form = {
        "email": "ivan@example.com",
        "password": GOOD_PASSWORD,
        "role": "seller",
        "personal_data_consent": "yes",
    }
    if token is not None:
        form["csrf_token"] = token
    return form


# Origin: null браузер шлёт со своей страницы при Referrer-Policy: no-referrer
def test_null_origin_with_valid_token_is_accepted(client: TestClient) -> None:
    token = csrf_token_from(client, "/register")

    response = client.post(
        "/register",
        data=_registration_form(token),
        headers={"Origin": "null"},
        follow_redirects=False,
    )

    assert response.status_code == 303
    assert len(query("SELECT id FROM users")) == 1


def test_null_origin_without_token_is_rejected(client: TestClient) -> None:
    client.get("/register")

    response = client.post(
        "/register", data=_registration_form(None), headers={"Origin": "null"}
    )

    assert response.status_code == 403
    assert query("SELECT id FROM users") == []


def test_registration_is_limited_per_ip(client: TestClient) -> None:
    for _ in range(10):
        assert register(client, password="short").status_code == 400

    response = register(client, password="short")

    assert response.status_code == 429
    assert int(response.headers["retry-after"]) > 0
    assert "Слишком много попыток" in response.text
