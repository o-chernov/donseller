import asyncio
from datetime import UTC, datetime, timedelta

from fastapi.testclient import TestClient

from app.core.database import worker_session
from app.modules.auth.domain.password_reset_token import create_password_reset_token
from conftest import csrf_token_from, log_in, log_out, query, register

# Сброс пароля: один ответ для любого email, одноразовая ссылка,
# новый пароль отзывает старые сессии

NEW_PASSWORD = "harbour-violet-1987"


def _request_reset(client: TestClient, email: str):
    token = csrf_token_from(client, "/password-reset")
    return client.post(
        "/password-reset", data={"email": email, "csrf_token": token}, follow_redirects=False
    )


# Ключ, как его создаёт подписчик, — для ссылки из письма
def _reset_token(created_at: datetime | None = None) -> str:
    user_id = query("SELECT id FROM users")[0]["id"]

    async def create() -> str:
        async with worker_session() as session:
            token = create_password_reset_token(session, user_id, created_at or datetime.now(UTC))
            await session.commit()
            return token

    return asyncio.run(create())


# CSRF-токен берём со страницы входа: на странице недействующей ссылки формы нет
def _set_new_password(client: TestClient, reset_token: str, password: str = NEW_PASSWORD):
    csrf_token = csrf_token_from(client, "/login")
    return client.post(
        "/password-reset/new",
        data={"token": reset_token, "password": password, "csrf_token": csrf_token},
        follow_redirects=False,
    )


def test_reset_request_answers_the_same_for_any_email(client: TestClient) -> None:
    register(client)
    log_out(client)

    known = _request_reset(client, "ivan@example.com")
    unknown = _request_reset(client, "nobody@example.com")

    assert known.headers["location"] == unknown.headers["location"] == "/password-reset?sent=true"
    events = query("SELECT name FROM outbox_events WHERE name = 'auth.password_reset_requested'")
    assert len(events) == 1
    assert "Проверьте почту" in client.get("/password-reset?sent=true").text


# Заблокированный, забыв пароль, тоже получает письмо: иначе он не сможет
# войти и узнать причину блокировки
def test_blocked_user_can_reset_password(client: TestClient) -> None:
    register(client)
    log_out(client)
    query("UPDATE users SET status = 'blocked'")

    _request_reset(client, "ivan@example.com")
    response = _set_new_password(client, _reset_token())

    events = query("SELECT name FROM outbox_events WHERE name = 'auth.password_reset_requested'")
    assert len(events) == 1
    assert response.status_code == 303
    assert client.get("/account", follow_redirects=False).headers["location"] == "/account/blocked"


def test_reset_emails_are_limited_per_address(client: TestClient) -> None:
    register(client)
    log_out(client)

    for _ in range(5):
        _request_reset(client, "ivan@example.com")

    events = query("SELECT name FROM outbox_events WHERE name = 'auth.password_reset_requested'")
    assert len(events) == 3


def test_new_password_signs_in_and_revokes_old_sessions(client: TestClient) -> None:
    register(client)
    log_out(client)
    reset_token = _reset_token()

    response = _set_new_password(client, reset_token)

    assert response.status_code == 303
    assert response.headers["location"] == "/account?notice=password_changed"
    assert "Пароль изменён" in client.get(response.headers["location"]).text

    sessions = query("SELECT revoked_at FROM user_sessions ORDER BY created_at")
    assert all(session["revoked_at"] is not None for session in sessions[:-1])
    assert sessions[-1]["revoked_at"] is None
    assert query("SELECT is_email_verified FROM users")[0]["is_email_verified"] is True
    events = [event["name"] for event in query("SELECT name FROM outbox_events")]
    assert "auth.password_changed" in events

    log_out(client)
    assert log_in(client, password=NEW_PASSWORD).status_code == 303


def test_reset_link_works_once(client: TestClient) -> None:
    register(client)
    log_out(client)
    reset_token = _reset_token()
    _set_new_password(client, reset_token)
    log_out(client)

    page = client.get(f"/password-reset/new?token={reset_token}")
    second_use = _set_new_password(client, reset_token, password="another-harbour-2027")

    assert page.status_code == 400
    assert "Ссылка устарела или уже использована" in page.text
    assert second_use.status_code == 400


def test_weak_new_password_keeps_link_alive(client: TestClient) -> None:
    register(client)
    log_out(client)
    reset_token = _reset_token()

    weak = _set_new_password(client, reset_token, password="qwerty123")

    assert weak.status_code == 400
    assert "Пароль часто встречается и ненадёжен" in weak.text
    assert _set_new_password(client, reset_token).status_code == 303


def test_expired_reset_link_is_rejected(client: TestClient) -> None:
    register(client)
    log_out(client)
    reset_token = _reset_token(created_at=datetime.now(UTC) - timedelta(hours=2))

    response = client.get(f"/password-reset/new?token={reset_token}")

    assert response.status_code == 400
    assert "Запросить новую ссылку" in response.text
