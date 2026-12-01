import uuid
from datetime import UTC, datetime, timedelta

import jwt
from fastapi.testclient import TestClient

from app.core.settings import settings
from app.modules.auth.domain.email_confirmation import create_email_confirmation_token
from conftest import csrf_token_from, query, register

# Подтверждение email: ссылка верна, истекла, email сменился, чужой тип токена;
# кнопка «Отправить ещё раз» и её лимит


def _registered_user() -> dict:
    return query("SELECT * FROM users")[0]


def test_confirmation_link_marks_email_verified(client: TestClient) -> None:
    register(client)
    user = _registered_user()
    token = create_email_confirmation_token(user["id"], user["email"], datetime.now(UTC))

    response = client.get(f"/confirm-email?token={token}")

    assert response.status_code == 200
    assert "Email подтверждён" in response.text
    assert _registered_user()["is_email_verified"] is True
    assert "Подтвердите email" not in client.get("/account").text


def test_expired_confirmation_link_is_rejected(client: TestClient) -> None:
    register(client)
    user = _registered_user()
    issued_long_ago = datetime.now(UTC) - timedelta(minutes=settings.EMAIL_TOKEN_TTL_MINUTES + 5)
    token = create_email_confirmation_token(user["id"], user["email"], issued_long_ago)

    response = client.get(f"/confirm-email?token={token}")

    assert response.status_code == 400
    assert "Ссылка устарела" in response.text
    assert _registered_user()["is_email_verified"] is False


def test_confirmation_link_for_old_email_is_rejected(client: TestClient) -> None:
    register(client)
    user = _registered_user()
    token = create_email_confirmation_token(user["id"], "old@example.com", datetime.now(UTC))

    assert client.get(f"/confirm-email?token={token}").status_code == 400
    assert _registered_user()["is_email_verified"] is False


def test_token_of_other_type_is_rejected(client: TestClient) -> None:
    register(client)
    user = _registered_user()
    now = datetime.now(UTC)
    token = jwt.encode(
        {
            "type": "access",
            "sub": str(user["id"]),
            "email": user["email"],
            "iat": now,
            "exp": now + timedelta(hours=1),
        },
        settings.SECRET_KEY,
        algorithm=settings.ALGORITHM,
    )

    assert client.get(f"/confirm-email?token={token}").status_code == 400


def test_garbage_and_missing_tokens_are_rejected(client: TestClient) -> None:
    assert client.get("/confirm-email?token=not-a-token").status_code == 400
    assert client.get("/confirm-email").status_code == 400
    unknown_user_token = create_email_confirmation_token(
        uuid.uuid4(), "ghost@example.com", datetime.now(UTC)
    )
    assert client.get(f"/confirm-email?token={unknown_user_token}").status_code == 400


def test_resend_adds_event_and_is_limited(client: TestClient) -> None:
    register(client)

    for _ in range(3):
        token = csrf_token_from(client, "/account")
        response = client.post(
            "/confirm-email/resend", data={"csrf_token": token}, follow_redirects=False
        )
        assert response.headers["location"] == "/account?notice=confirmation_sent"

    token = csrf_token_from(client, "/account")
    limited = client.post("/confirm-email/resend", data={"csrf_token": token}, follow_redirects=False)

    assert limited.headers["location"] == "/account?notice=resend_limited"
    names = [event["name"] for event in query("SELECT name FROM outbox_events ORDER BY created_at")]
    assert names == ["auth.user_registered"] + ["auth.email_confirmation_requested"] * 3


def test_resend_requires_login(client: TestClient) -> None:
    token = csrf_token_from(client, "/login")

    response = client.post("/confirm-email/resend", data={"csrf_token": token}, follow_redirects=False)

    assert response.headers["location"] == "/login"
