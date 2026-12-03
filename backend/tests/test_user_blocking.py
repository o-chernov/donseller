import uuid

from fastapi.testclient import TestClient

from app.core.templating import templates
from app.modules.management_app.domain.user_block import BlockReason
from conftest import csrf_token_from, log_in, log_out, make_admin, query, register

# Блокировка из раздела «Пользователи»: запись в журнал и статус меняются
# сразу, в одной транзакции. Заблокированный входит, видит причину и контакты,
# а разделы кабинета ему закрыты

SELLER_EMAIL = "ivan@example.com"
ADMIN_EMAIL = "boss@example.com"


def _user_id(email: str) -> str:
    return str(query("SELECT id FROM users WHERE email = :email", email=email)[0]["id"])


def _status(email: str = SELLER_EMAIL) -> str:
    return query("SELECT status FROM users WHERE email = :email", email=email)[0]["status"]


# Продавец и админ; вошёл админ. Возвращает id продавца
def _seller_and_admin(client: TestClient) -> str:
    register(client, email=SELLER_EMAIL)
    log_out(client)
    register(client, email=ADMIN_EMAIL)
    make_admin(ADMIN_EMAIL)
    return _user_id(SELLER_EMAIL)


def _block(client: TestClient, user_id: str, reason: str = "spam", comment: str = ""):
    return client.post(
        f"/account/users/{user_id}/block",
        data={
            "reason": reason,
            "comment": comment,
            "shown": "50",
            "csrf_token": csrf_token_from(client, "/account/users"),
        },
        follow_redirects=False,
    )


def _unblock(client: TestClient, user_id: str):
    return client.post(
        f"/account/users/{user_id}/unblock",
        data={"shown": "50", "csrf_token": csrf_token_from(client, "/account/users")},
        follow_redirects=False,
    )


def test_admin_blocks_seller_at_once(client: TestClient) -> None:
    seller_id = _seller_and_admin(client)

    response = _block(client, seller_id)

    assert response.status_code == 303
    assert response.headers["location"] == "/account/users?shown=50&notice=user_blocked"
    assert _status() == "blocked"
    journal = query("SELECT action, reason, comment, admin_id FROM user_blocks")
    assert journal == [
        {
            "action": "blocked",
            "reason": "spam",
            "comment": None,
            "admin_id": uuid.UUID(_user_id(ADMIN_EMAIL)),
        }
    ]
    assert "Пользователь заблокирован" in client.get(response.headers["location"]).text


def test_blocked_user_signs_in_and_sees_only_reason(client: TestClient) -> None:
    seller_id = _seller_and_admin(client)
    _block(client, seller_id)
    log_out(client)

    signed_in = log_in(client, email=SELLER_EMAIL)
    page = client.get("/account/blocked")

    assert signed_in.status_code == 303
    assert page.status_code == 200
    assert page.headers["cache-control"] == "no-store"
    assert "Блокировка, нарушение правил сайта: Спам." in page.text
    assert "Без дополнительных комментариев от администрации сайта." in page.text
    assert "mailto:chernovoleg721@yandex.ru" in page.text
    assert "https://t.me/chernov_developer" in page.text
    for path in (
        "/account",
        "/account/messages",
        "/account/settings",
        "/account/settings/password",
    ):
        response = client.get(path, follow_redirects=False)
        assert response.headers["location"] == "/account/blocked"
    assert log_out(client).status_code == 303


def test_block_comment_is_shown_to_user(client: TestClient) -> None:
    seller_id = _seller_and_admin(client)
    _block(client, seller_id, reason="fraud", comment="Обман покупателей <b>")
    log_out(client)
    log_in(client, email=SELLER_EMAIL)

    page = client.get("/account/blocked")

    assert "Блокировка, нарушение правил сайта: Мошенничество." in page.text
    assert "Комментарий администрации: Обман покупателей &lt;b&gt;" in page.text
    assert "Без дополнительных комментариев" not in page.text


# Комментарий чистится как любой текст из формы: символ NUL PostgreSQL
# не принял бы (ошибка 500), а перенос строки из браузера (\r\n) — один \n
def test_block_comment_is_cleaned_of_control_characters(client: TestClient) -> None:
    seller_id = _seller_and_admin(client)

    response = _block(client, seller_id, reason="other", comment="Спам\x00 в описании\r\nвторая строка")

    assert response.status_code == 303
    assert _status() == "blocked"
    [journal] = query("SELECT comment FROM user_blocks")
    assert journal["comment"] == "Спам  в описании\nвторая строка"


def test_other_reason_needs_comment(client: TestClient) -> None:
    seller_id = _seller_and_admin(client)

    response = _block(client, seller_id, reason="other")

    assert response.status_code == 400
    assert "Для «Другого нарушения» напишите комментарий" in response.text
    assert _status() == "active"
    assert query("SELECT id FROM user_blocks") == []


def test_unknown_reason_and_long_comment_are_rejected(client: TestClient) -> None:
    seller_id = _seller_and_admin(client)

    unknown = _block(client, seller_id, reason="dislike")
    too_long = _block(client, seller_id, comment="а" * 501)

    assert unknown.status_code == too_long.status_code == 400
    assert "Выберите причину блокировки" in unknown.text
    assert "Комментарий длиннее 500 символов" in too_long.text
    assert _status() == "active"


def test_admin_cannot_be_blocked(client: TestClient) -> None:
    _seller_and_admin(client)

    response = _block(client, _user_id(ADMIN_EMAIL))

    assert response.status_code == 400
    assert "Администратора заблокировать нельзя" in response.text
    assert _status(ADMIN_EMAIL) == "active"


def test_repeated_block_changes_nothing(client: TestClient) -> None:
    seller_id = _seller_and_admin(client)

    _block(client, seller_id)
    _block(client, seller_id, reason="abuse")

    assert len(query("SELECT id FROM user_blocks")) == 1


def test_unblock_restores_access(client: TestClient) -> None:
    seller_id = _seller_and_admin(client)
    _block(client, seller_id)

    response = _unblock(client, seller_id)

    assert response.headers["location"] == "/account/users?shown=50&notice=user_unblocked"
    assert _status() == "active"
    actions = query("SELECT action FROM user_blocks ORDER BY created_at")
    assert [row["action"] for row in actions] == ["blocked", "unblocked"]
    log_out(client)
    log_in(client, email=SELLER_EMAIL)
    # Разделы снова открыты: главная продавца ведёт в «Мою точку»,
    # а не на страницу блокировки
    assert client.get("/account", follow_redirects=False).headers["location"] == "/account/points"
    assert client.get("/account/points", follow_redirects=False).status_code == 200


# Кривой id в адресе — «Пользователь не найден» над списком, а не JSON 422
# с введённым значением (principles.md: из 422 вырезается input)
def test_wrong_id_in_address_shows_user_not_found(client: TestClient) -> None:
    _seller_and_admin(client)

    blocked = _block(client, "not-a-uuid-zz")
    unblocked = _unblock(client, "not-a-uuid-zz")

    for response in (blocked, unblocked):
        assert response.status_code == 404
        assert response.headers["content-type"].startswith("text/html")
        assert "Пользователь не найден" in response.text
        assert "not-a-uuid-zz" not in response.text
    assert _status() == "active"


def test_users_section_is_only_for_admin(client: TestClient) -> None:
    guest = client.get("/account/users", follow_redirects=False)
    register(client)
    seller_page = client.get("/account/users", follow_redirects=False)
    seller_block = client.post(
        f"/account/users/{_user_id(SELLER_EMAIL)}/block",
        data={"reason": "spam", "csrf_token": csrf_token_from(client, "/account")},
        follow_redirects=False,
    )

    assert guest.headers["location"] == "/login"
    assert seller_page.headers["location"] == "/account"
    assert seller_block.headers["location"] == "/account"
    assert _status() == "active"


def test_block_requires_csrf_token(client: TestClient) -> None:
    seller_id = _seller_and_admin(client)
    client.get("/account/users")

    response = client.post(f"/account/users/{seller_id}/block", data={"reason": "spam"})

    assert response.status_code == 403
    assert _status() == "active"


# Заблокировали SQL-запросом: журнала нет, причина неизвестна
def test_blocked_user_without_journal_sees_general_text(client: TestClient) -> None:
    register(client)
    query("UPDATE users SET status = 'blocked'")

    page = client.get("/account/blocked")

    assert "Блокировка, нарушение правил сайта." in page.text
    assert "Без дополнительных комментариев" not in page.text


def test_active_user_is_sent_from_blocked_page(client: TestClient) -> None:
    register(client)

    response = client.get("/account/blocked", follow_redirects=False)

    assert response.headers["location"] == "/account"


def test_every_block_reason_has_name() -> None:
    macros = templates.env.get_template("management_app/templates/block_reasons.html").module
    for reason in BlockReason:
        assert macros.block_reason_name(reason).strip()
