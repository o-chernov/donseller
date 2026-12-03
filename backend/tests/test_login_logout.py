from datetime import UTC, datetime, timedelta

from fastapi.testclient import TestClient

from conftest import (
    csrf_token_from,
    log_in,
    log_out,
    query,
    register,
    set_cookie_headers,
)

# Вход, выход, сессии: успех, одна ошибка для всех случаев, блокировка,
# лимит попыток, истечение и продление сессии


def _register_and_sign_out(client: TestClient) -> None:
    register(client)
    log_out(client)


def test_login_opens_account_and_changes_csrf_token(client: TestClient) -> None:
    _register_and_sign_out(client)
    token_before_login = csrf_token_from(client, "/login")

    response = log_in(client)

    assert response.status_code == 303
    assert response.headers["location"] == "/account"
    cookies = set_cookie_headers(response)
    assert any(cookie.startswith("__Host-session=") for cookie in cookies)
    new_csrf = next(cookie for cookie in cookies if cookie.startswith("__Host-csrf="))
    assert token_before_login not in new_csrf
    assert client.get("/account").status_code == 200


def test_login_over_live_session_revokes_the_old_one(client: TestClient) -> None:
    register(client)

    # Вход поверх действующей сессии — например, из старой вкладки с формой
    response = log_in(client)

    assert response.status_code == 303
    sessions = query("SELECT revoked_at FROM user_sessions ORDER BY created_at")
    assert len(sessions) == 2
    assert sessions[0]["revoked_at"] is not None
    assert sessions[1]["revoked_at"] is None
    assert client.get("/account").status_code == 200


def test_wrong_password_and_unknown_email_get_the_same_answer(client: TestClient) -> None:
    _register_and_sign_out(client)

    wrong_password = log_in(client, password="not-the-password-2026")
    unknown_email = log_in(client, email="nobody@example.com")

    assert wrong_password.status_code == unknown_email.status_code == 400
    assert "Неверный email или пароль" in wrong_password.text
    assert "Неверный email или пароль" in unknown_email.text
    # Email возвращается в форму, пароль — нет
    assert 'value="ivan@example.com"' in wrong_password.text


# Заблокированный входит по верному паролю и попадает на страницу с причиной
# блокировки; с неверным паролем ответ тот же, что у всех
def test_blocked_user_signs_in_and_is_sent_to_block_notice(client: TestClient) -> None:
    _register_and_sign_out(client)
    query("UPDATE users SET status = 'blocked'")

    wrong_password = log_in(client, password="not-the-password-2026")
    correct_password = log_in(client)

    assert wrong_password.status_code == 400
    assert correct_password.status_code == 303
    response = client.get("/account", follow_redirects=False)
    assert response.headers["location"] == "/account/blocked"


# Блокировка действует сразу: уже вошедший на следующем запросе видит
# страницу блокировки, а не кабинет. Вход при этом сохраняется
def test_blocked_user_loses_sections_at_once(client: TestClient) -> None:
    register(client)
    query("UPDATE users SET status = 'blocked'")

    response = client.get("/account", follow_redirects=False)

    assert response.status_code == 303
    assert response.headers["location"] == "/account/blocked"
    assert client.get("/account/blocked").status_code == 200


def test_login_attempts_are_limited_per_email(client: TestClient) -> None:
    _register_and_sign_out(client)
    for _ in range(10):
        assert log_in(client, password="not-the-password-2026").status_code == 400

    # Одиннадцатая попытка — отказ без проверки пароля, даже верного
    response = log_in(client)

    assert response.status_code == 429
    assert 0 < int(response.headers["retry-after"]) <= 15 * 60
    assert "Слишком много попыток" in response.text


def test_successful_login_resets_attempt_counter(client: TestClient) -> None:
    _register_and_sign_out(client)
    for _ in range(5):
        log_in(client, password="not-the-password-2026")

    assert log_in(client).status_code == 303
    assert query("SELECT * FROM login_attempts") == []


def test_logout_revokes_session_and_removes_cookie(client: TestClient) -> None:
    register(client)

    response = log_out(client)

    assert response.status_code == 303
    assert response.headers["location"] == "/"
    session_cookie = next(
        cookie for cookie in set_cookie_headers(response) if cookie.startswith("__Host-session=")
    )
    assert "Max-Age=0" in session_cookie
    sessions = query("SELECT revoked_at FROM user_sessions")
    assert sessions[0]["revoked_at"] is not None
    assert client.get("/account", follow_redirects=False).status_code == 303


def test_logout_without_csrf_token_does_nothing(client: TestClient) -> None:
    register(client)

    response = client.post("/logout", follow_redirects=False)

    assert response.headers["location"] == "/account"
    assert query("SELECT revoked_at FROM user_sessions")[0]["revoked_at"] is None


def test_logout_without_session_is_harmless(client: TestClient) -> None:
    token = csrf_token_from(client, "/login")

    response = client.post("/logout", data={"csrf_token": token}, follow_redirects=False)

    assert response.status_code == 303
    assert response.headers["location"] == "/"


def test_expired_session_sends_to_login_and_removes_cookie(client: TestClient) -> None:
    register(client)
    query("UPDATE user_sessions SET expires_at = now() - interval '1 minute'")

    response = client.get("/account", follow_redirects=False)

    assert response.headers["location"] == "/login"
    assert any(
        cookie.startswith("__Host-session=") and "Max-Age=0" in cookie
        for cookie in set_cookie_headers(response)
    )


# Страница кабинета, которая сразу отвечает 200 (а не редиректом, как главная
# продавца): cookie продлённой сессии приходит в её же ответе
def test_session_is_extended_once_a_day(client: TestClient) -> None:
    register(client)
    expires_soon = datetime.now(UTC) + timedelta(days=10)
    query("UPDATE user_sessions SET expires_at = :expires_at", expires_at=expires_soon)

    response = client.get("/account/settings")

    assert response.status_code == 200
    extended = query("SELECT expires_at FROM user_sessions")[0]["expires_at"]
    assert extended > datetime.now(UTC) + timedelta(days=29)
    assert any(cookie.startswith("__Host-session=") for cookie in set_cookie_headers(response))

    # Следующий заход в те же сутки — без записи в базу и без новой cookie
    second = client.get("/account/settings")
    assert not any(cookie.startswith("__Host-session=") for cookie in set_cookie_headers(second))
