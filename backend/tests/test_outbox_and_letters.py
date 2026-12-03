import asyncio
import re
import smtplib
from email import message_from_bytes
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi.testclient import TestClient

from app.core import mailer
from app.core.email_templating import render_html
from app.core.outbox import relay_outbox_events
from app.modules.auth.domain.email_confirmation import read_email_confirmation_token
from app.modules.auth.subscribers import (
    send_email_confirmation,
    send_password_change_code,
    send_password_changed_notice,
    send_password_reset_link,
)
from conftest import (
    GOOD_PASSWORD,
    Letter,
    csrf_token_from,
    deliver_outbox_events,
    log_out,
    query,
    register,
)

# Outbox и письма: ретранслятор ставит задачи подписчикам, подписчики собирают
# письма из текста и HTML. Ни RabbitMQ, ни SMTP не нужны: очередь и отправка
# подменены


class RecordingSubscriber:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def apply_async(self, *, kwargs: dict[str, Any]) -> None:
        self.calls.append(kwargs)


def _link_from(text: str) -> str:
    return next(line for line in text.splitlines() if line.startswith("http"))


# В каждом письме есть HTML-версия: общий макет и та же ссылка, что в тексте
def _assert_html_matches_text(letter: Letter, link: str) -> None:
    assert letter.html.startswith("<!doctype html>")
    assert ">Donseller</td>" in letter.html
    assert f'href="{link.replace("&", "&amp;")}"' in letter.html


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
    client: TestClient, sent_letters: list[Letter]
) -> None:
    register(client)
    user = query("SELECT * FROM users")[0]

    send_email_confirmation.send_email_confirmation(user_id=str(user["id"]))

    letter = sent_letters[0]
    assert letter.recipient == "ivan@example.com"
    assert letter.subject == "Подтвердите email на Donseller"
    assert "Ссылка действует 6 ч." in letter.text
    link = _link_from(letter.text)
    token = parse_qs(urlsplit(link).query)["token"][0]
    assert read_email_confirmation_token(token) == (user["id"], "ivan@example.com")
    _assert_html_matches_text(letter, link)
    assert "Подтвердить email" in letter.html


def test_link_lifetime_is_written_in_hours_or_minutes() -> None:
    assert send_email_confirmation.link_lifetime_text(360) == "6 ч."
    assert send_email_confirmation.link_lifetime_text(90) == "90 мин."
    assert send_email_confirmation.link_lifetime_text(30) == "30 мин."


def test_letter_tasks_retry_on_any_error() -> None:
    for task in (
        send_email_confirmation.send_email_confirmation,
        send_password_reset_link.send_password_reset_link,
        send_password_changed_notice.send_password_changed_notice,
        send_password_change_code.send_password_change_code,
    ):
        assert task.autoretry_for == (Exception,)
        assert task.max_retries == 12


def test_verified_email_gets_no_confirmation_letter(
    client: TestClient, sent_letters: list[Letter]
) -> None:
    register(client)
    query("UPDATE users SET is_email_verified = true")
    user_id = str(query("SELECT id FROM users")[0]["id"])

    send_email_confirmation.send_email_confirmation(user_id=user_id)

    assert sent_letters == []


def test_reset_letter_link_opens_new_password_form(
    client: TestClient, sent_letters: list[Letter]
) -> None:
    register(client)
    log_out(client)
    user_id = str(query("SELECT id FROM users")[0]["id"])

    send_password_reset_link.send_password_reset_link(user_id=user_id)

    letter = sent_letters[0]
    assert letter.recipient == "ivan@example.com"
    assert letter.subject == "Сброс пароля на Donseller"
    link = _link_from(letter.text)
    _assert_html_matches_text(letter, link)
    parts = urlsplit(link)
    assert parts.path == "/password-reset/new"
    page = client.get(f"{parts.path}?{parts.query}")
    assert page.status_code == 200
    assert "Новый пароль" in page.text


def test_password_changed_letter_points_to_reset(
    client: TestClient, sent_letters: list[Letter]
) -> None:
    register(client)
    user_id = str(query("SELECT id FROM users")[0]["id"])

    send_password_changed_notice.send_password_changed_notice(user_id=user_id)

    letter = sent_letters[0]
    assert letter.subject == "Пароль на Donseller изменён"
    link = _link_from(letter.text)
    assert link.endswith("/password-reset")
    _assert_html_matches_text(letter, link)


# Письмо с кодом: код из 6 цифр есть и в тексте, и в HTML, а в базе — только хеш
def test_password_change_letter_has_code(client: TestClient, sent_letters: list[Letter]) -> None:
    register(client)
    client.post(
        "/account/settings/password",
        data={
            "current_password": GOOD_PASSWORD,
            "password": "copper-meadow-2026",
            "csrf_token": csrf_token_from(client, "/account/settings/password"),
        },
    )

    deliver_outbox_events()

    letter = next(letter for letter in sent_letters if letter.subject.startswith("Код"))
    code = re.search(r"^(\d{6})$", letter.text, re.MULTILINE).group(1)
    assert f">{code}</p>" in letter.html
    assert "Код действует 15 минут" in letter.text
    stored = query("SELECT code_hash FROM password_change_requests")[0]["code_hash"]
    assert stored is not None and code not in stored


# Данные в HTML-письме экранируются: ссылка с кавычками не ломает разметку
def test_html_letters_escape_data() -> None:
    html = render_html(
        "auth/emails/password_reset.html",
        subject="Сброс пароля на Donseller",
        link='https://donseller.ru/?a="><script>',
    )

    assert "<script>" not in html
    assert "&#34;&gt;&lt;script&gt;" in html


# Письмо уходит как multipart/alternative: сначала текст, потом HTML —
# почтовая программа покажет HTML, а текст останется запасным
def test_mailer_sends_text_and_html(monkeypatch: pytest.MonkeyPatch) -> None:
    sent: list[bytes] = []

    class FakeSmtp:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            pass

        def __enter__(self) -> "FakeSmtp":
            return self

        def __exit__(self, *args: Any) -> None:
            pass

        def starttls(self, **kwargs: Any) -> None:
            pass

        def login(self, *args: Any) -> None:
            pass

        def send_message(self, message: Any) -> None:
            sent.append(message.as_bytes())

    monkeypatch.setattr(smtplib, "SMTP", FakeSmtp)
    monkeypatch.setattr(smtplib, "SMTP_SSL", FakeSmtp)

    mailer.send_email("ivan@example.com", "Тема", "Текст письма", "<p>HTML письма</p>")

    message = message_from_bytes(sent[0])
    assert message.get_content_type() == "multipart/alternative"
    parts = [part.get_content_type() for part in message.get_payload()]
    assert parts == ["text/plain", "text/html"]
