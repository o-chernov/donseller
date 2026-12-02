import asyncio
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi.testclient import TestClient

from app.core.outbox import relay_outbox_events
from app.modules.auth.domain.email_confirmation import read_email_confirmation_token
from app.modules.auth.subscribers import (
    send_email_confirmation,
    send_password_changed_notice,
    send_password_reset_link,
)
from conftest import log_out, query, register

# Outbox и письма: ретранслятор ставит задачи подписчикам, подписчики собирают
# письма. Ни RabbitMQ, ни SMTP не нужны: очередь и отправка подменены


class RecordingSubscriber:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def apply_async(self, *, kwargs: dict[str, Any]) -> None:
        self.calls.append(kwargs)


@pytest.fixture
def sent_letters(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str, str]]:
    letters: list[tuple[str, str, str]] = []

    def record(recipient: str, subject: str, text: str) -> None:
        letters.append((recipient, subject, text))

    for module in (send_email_confirmation, send_password_reset_link, send_password_changed_notice):
        monkeypatch.setattr(module, "send_email", record)
    return letters


def _link_from(text: str) -> str:
    return next(line for line in text.splitlines() if line.startswith("http"))


def test_relay_hands_events_to_subscribers_once(client: TestClient) -> None:
    register(client)
    user_id = str(query("SELECT id FROM users")[0]["id"])
    subscriber = RecordingSubscriber()

    relayed = asyncio.run(relay_outbox_events({"auth.user_registered": [subscriber]}))
    relayed_again = asyncio.run(relay_outbox_events({"auth.user_registered": [subscriber]}))

    assert relayed == 1
    assert relayed_again == 0
    assert subscriber.calls == [{"user_id": user_id}]
    assert query("SELECT published_at FROM outbox_events")[0]["published_at"] is not None


def test_confirmation_letter_has_working_link(
    client: TestClient, sent_letters: list[tuple[str, str, str]]
) -> None:
    register(client)
    user = query("SELECT * FROM users")[0]

    send_email_confirmation.send_email_confirmation(user_id=str(user["id"]))

    recipient, subject, text = sent_letters[0]
    assert recipient == "ivan@example.com"
    assert subject == "Подтвердите email на Donseller"
    assert "Ссылка действует 6 ч." in text
    token = parse_qs(urlsplit(_link_from(text)).query)["token"][0]
    assert read_email_confirmation_token(token) == (user["id"], "ivan@example.com")


def test_link_lifetime_is_written_in_hours_or_minutes() -> None:
    assert send_email_confirmation.link_lifetime_text(360) == "6 ч."
    assert send_email_confirmation.link_lifetime_text(90) == "90 мин."
    assert send_email_confirmation.link_lifetime_text(30) == "30 мин."


def test_letter_tasks_retry_on_any_error() -> None:
    for task in (
        send_email_confirmation.send_email_confirmation,
        send_password_reset_link.send_password_reset_link,
        send_password_changed_notice.send_password_changed_notice,
    ):
        assert task.autoretry_for == (Exception,)
        assert task.max_retries == 12


def test_verified_email_gets_no_confirmation_letter(
    client: TestClient, sent_letters: list[tuple[str, str, str]]
) -> None:
    register(client)
    query("UPDATE users SET is_email_verified = true")
    user_id = str(query("SELECT id FROM users")[0]["id"])

    send_email_confirmation.send_email_confirmation(user_id=user_id)

    assert sent_letters == []


def test_reset_letter_link_opens_new_password_form(
    client: TestClient, sent_letters: list[tuple[str, str, str]]
) -> None:
    register(client)
    log_out(client)
    user_id = str(query("SELECT id FROM users")[0]["id"])

    send_password_reset_link.send_password_reset_link(user_id=user_id)

    recipient, subject, text = sent_letters[0]
    assert recipient == "ivan@example.com"
    assert subject == "Сброс пароля на Donseller"
    link = urlsplit(_link_from(text))
    assert link.path == "/password-reset/new"
    page = client.get(f"{link.path}?{link.query}")
    assert page.status_code == 200
    assert "Новый пароль" in page.text


def test_password_changed_letter_points_to_reset(
    client: TestClient, sent_letters: list[tuple[str, str, str]]
) -> None:
    register(client)
    user_id = str(query("SELECT id FROM users")[0]["id"])

    send_password_changed_notice.send_password_changed_notice(user_id=user_id)

    recipient, subject, text = sent_letters[0]
    assert subject == "Пароль на Donseller изменён"
    assert _link_from(text).endswith("/password-reset")
