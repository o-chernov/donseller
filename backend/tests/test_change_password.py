import re

from fastapi.testclient import TestClient

from conftest import (
    GOOD_PASSWORD,
    Letter,
    csrf_token_from,
    deliver_outbox_events,
    log_in,
    log_out,
    query,
    register,
    set_cookie_headers,
)

# Смена пароля в кабинете: текущий и новый пароль → код из письма → новый пароль.
# Код действует 15 минут и сгорает после 5 неверных вводов

NEW_PASSWORD = "copper-meadow-2026"
PASSWORD_PAGE = "/account/settings/password"
CODE_PAGE = "/account/settings/password/confirm"


def _request_change(
    client: TestClient, current_password: str = GOOD_PASSWORD, new_password: str = NEW_PASSWORD
):
    return client.post(
        PASSWORD_PAGE,
        data={
            "current_password": current_password,
            "password": new_password,
            "csrf_token": csrf_token_from(client, PASSWORD_PAGE),
        },
        follow_redirects=False,
    )


# Код из последнего письма о смене пароля
def _code_from_letters(sent_letters: list[Letter]) -> str:
    deliver_outbox_events()
    letter = [letter for letter in sent_letters if letter.subject.startswith("Код")][-1]
    return re.search(r"^(\d{6})$", letter.text, re.MULTILINE).group(1)


def _confirm(client: TestClient, code: str):
    return client.post(
        CODE_PAGE,
        data={"code": code, "csrf_token": csrf_token_from(client, CODE_PAGE)},
        follow_redirects=False,
    )


# Неверный код той же длины
def _wrong_code(code: str) -> str:
    return f"{(int(code) + 1) % 1_000_000:06d}"


def test_password_changes_after_code_from_letter(
    client: TestClient, sent_letters: list[Letter]
) -> None:
    register(client)

    requested = _request_change(client)

    assert requested.status_code == 303
    assert requested.headers["location"] == CODE_PAGE
    code = _code_from_letters(sent_letters)

    confirmed = _confirm(client, code)

    assert confirmed.status_code == 303
    assert confirmed.headers["location"] == "/account/settings?notice=password_changed"
    assert any(cookie.startswith("__Host-session=") for cookie in set_cookie_headers(confirmed))
    assert "Пароль изменён" in client.get(confirmed.headers["location"]).text
    deliver_outbox_events()
    assert any(letter.subject == "Пароль на Donseller изменён" for letter in sent_letters)

    log_out(client)
    assert log_in(client).status_code == 400
    assert log_in(client, password=NEW_PASSWORD).status_code == 303


# Вход с другого устройства — строка сессии в базе
def test_password_change_ends_other_sessions(
    client: TestClient, sent_letters: list[Letter]
) -> None:
    register(client)
    user_id = query("SELECT id FROM users")[0]["id"]
    query(
        "INSERT INTO user_sessions (id, user_id, token_hash, expires_at)"
        " VALUES (gen_random_uuid(), :user_id, 'other-device', now() + interval '30 days')",
        user_id=user_id,
    )

    _request_change(client)
    _confirm(client, _code_from_letters(sent_letters))

    other_device = query("SELECT revoked_at FROM user_sessions WHERE token_hash = 'other-device'")
    assert other_device[0]["revoked_at"] is not None
    active = query("SELECT id FROM user_sessions WHERE revoked_at IS NULL")
    assert len(active) == 1
    assert client.get("/account/settings").status_code == 200


def test_wrong_current_password_sends_no_code(client: TestClient) -> None:
    register(client)

    response = _request_change(client, current_password="not-my-password-2026")

    assert response.status_code == 400
    assert "Неверный текущий пароль" in response.text
    assert query("SELECT id FROM password_change_requests") == []


def test_weak_new_password_sends_no_code(client: TestClient) -> None:
    register(client)

    response = _request_change(client, new_password="password123")

    assert response.status_code == 400
    assert "Пароль часто встречается" in response.text
    assert query("SELECT id FROM password_change_requests") == []


def test_code_burns_after_five_wrong_attempts(
    client: TestClient, sent_letters: list[Letter]
) -> None:
    register(client)
    _request_change(client)
    code = _code_from_letters(sent_letters)

    for attempts_left in (4, 3, 2, 1):
        response = _confirm(client, _wrong_code(code))
        assert response.status_code == 400
        assert f"Неверный код. Осталось попыток: {attempts_left}" in response.text
    fifth = _confirm(client, _wrong_code(code))
    correct_too_late = _confirm(client, code)

    assert "Код больше не действует" in fifth.text
    assert "Код больше не действует" in correct_too_late.text
    log_out(client)
    assert log_in(client).status_code == 303


def test_expired_code_is_rejected(client: TestClient, sent_letters: list[Letter]) -> None:
    register(client)
    _request_change(client)
    code = _code_from_letters(sent_letters)
    query("UPDATE password_change_requests SET expires_at = now() - interval '1 minute'")

    response = _confirm(client, code)

    assert response.status_code == 400
    assert "Код больше не действует" in response.text


def test_new_code_replaces_old_and_resends_are_limited(
    client: TestClient, sent_letters: list[Letter]
) -> None:
    register(client)
    _request_change(client)
    old_code = _code_from_letters(sent_letters)

    resent = client.post(
        "/account/settings/password/resend",
        data={"csrf_token": csrf_token_from(client, CODE_PAGE)},
        follow_redirects=False,
    )
    new_code = _code_from_letters(sent_letters)

    assert resent.headers["location"] == f"{CODE_PAGE}?sent=true"
    if new_code != old_code:
        assert "Неверный код" in _confirm(client, old_code).text
    assert _confirm(client, new_code).status_code == 303

    # Один повтор уже был: ещё два — и четвёртый за 15 минут не пройдёт
    _request_change(client, current_password=NEW_PASSWORD, new_password=GOOD_PASSWORD + "-x")
    for _ in range(2):
        client.post(
            "/account/settings/password/resend",
            data={"csrf_token": csrf_token_from(client, CODE_PAGE)},
        )
    limited = client.post(
        "/account/settings/password/resend",
        data={"csrf_token": csrf_token_from(client, CODE_PAGE)},
    )
    assert limited.status_code == 429
    assert "Слишком много попыток" in limited.text


def test_code_page_needs_started_change(client: TestClient) -> None:
    register(client)

    response = client.get(CODE_PAGE, follow_redirects=False)

    assert response.status_code == 303
    assert response.headers["location"] == PASSWORD_PAGE


def test_password_change_requires_csrf_token(client: TestClient) -> None:
    register(client)
    client.get(PASSWORD_PAGE)

    response = client.post(
        PASSWORD_PAGE, data={"current_password": GOOD_PASSWORD, "password": NEW_PASSWORD}
    )

    assert response.status_code == 403
    assert query("SELECT id FROM password_change_requests") == []


def test_password_change_pages_are_closed_to_guest_and_blocked(client: TestClient) -> None:
    guest = client.get(PASSWORD_PAGE, follow_redirects=False)
    register(client)
    query("UPDATE users SET status = 'blocked'")
    blocked = client.get(PASSWORD_PAGE, follow_redirects=False)

    assert guest.headers["location"] == "/login"
    assert blocked.headers["location"] == "/account/blocked"
