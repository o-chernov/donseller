from fastapi.testclient import TestClient

from app.modules.management_app.features.users.service import MAX_SHOWN_USERS, normalize_shown
from conftest import make_admin, query, register

# Раздел админа «Пользователи»: сначала новые, порциями по 50,
# колонки — роль, статус с причиной, подтверждение email, регистрация,
# последний вход

ADMIN_EMAIL = "boss@example.com"


# Пользователи без входов: регистрировались по минуте назад и раньше
def _insert_users(count: int) -> None:
    query(
        "INSERT INTO users (id, email, password_hash, role, status, created_at, updated_at)"
        " SELECT gen_random_uuid(), 'user' || n || '@example.com', 'not-a-hash', 'buyer',"
        " 'active', now() - n * interval '1 minute', now()"
        " FROM generate_series(1, :count) AS n",
        count=count,
    )


def _sign_in_admin(client: TestClient) -> None:
    register(client, email=ADMIN_EMAIL)
    make_admin(ADMIN_EMAIL)


def _rows(html: str) -> int:
    return html.count('<tr id="user-')


# Email в ячейке таблицы: после @ стоит место для переноса <wbr />
def _email_cell(email: str) -> str:
    return email.replace("@", "@<wbr />")


# Строка таблицы с этим email. Email админа есть и выше таблицы —
# в блоке «кто вошёл» и в плашке подтверждения, поэтому ищем после <tbody>
def _row_of(html: str, email: str) -> str:
    start = html.index(_email_cell(email), html.index("<tbody>"))
    return html[start : html.index("</tr>", start)]


def test_list_shows_newest_fifty_and_more_button(client: TestClient) -> None:
    _insert_users(55)
    _sign_in_admin(client)

    response = client.get("/account/users")

    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    assert _rows(response.text) == 50
    admin_in_table = response.text.index(_email_cell(ADMIN_EMAIL), response.text.index("<tbody>"))
    first_row = response.text.index('id="user-1"')
    assert first_row < admin_in_table < response.text.index('id="user-2"')
    assert 'href="/account/users?shown=100#user-51"' in response.text


def test_more_button_adds_next_portion(client: TestClient) -> None:
    _insert_users(55)
    _sign_in_admin(client)

    response = client.get("/account/users?shown=100")

    assert _rows(response.text) == 56
    assert "Показать ещё" not in response.text


def test_shown_count_is_normalized() -> None:
    assert normalize_shown(None) == 50
    assert normalize_shown("abc") == 50
    assert normalize_shown("0") == 50
    assert normalize_shown("70") == 100
    assert normalize_shown("150") == 150
    assert normalize_shown("9" * 30) == MAX_SHOWN_USERS


def test_bad_shown_in_address_shows_first_portion(client: TestClient) -> None:
    _insert_users(55)
    _sign_in_admin(client)

    response = client.get("/account/users?shown=abc")

    assert response.status_code == 200
    assert _rows(response.text) == 50


def test_columns_show_role_status_dates_and_last_sign_in(client: TestClient) -> None:
    query(
        "INSERT INTO users (id, email, password_hash, role, status, created_at, updated_at)"
        " VALUES (gen_random_uuid(), 'olga@example.com', 'not-a-hash', 'seller', 'blocked',"
        " '2026-12-02 15:40:00+00', now())"
    )
    olga_id = query("SELECT id FROM users WHERE email = 'olga@example.com'")[0]["id"]
    query(
        "INSERT INTO user_blocks (id, user_id, action, reason, created_at)"
        " VALUES (gen_random_uuid(), :user_id, 'blocked', 'spam', '2026-12-02 16:03:00+00')",
        user_id=olga_id,
    )
    _sign_in_admin(client)

    html = client.get("/account/users").text
    olga_row = _row_of(html, "olga@example.com")
    admin_row = _row_of(html, ADMIN_EMAIL)

    # Время — по Москве (UTC+3)
    assert "Продавец" in olga_row
    assert "Заблокирован" in olga_row
    assert "Спам · 02.12.2026 19:03" in olga_row
    assert "02.12.2026 18:40" in olga_row
    assert "Разблокировать" in olga_row
    assert ">нет<" in olga_row
    assert ">—<" in olga_row
    assert "Администратор" in admin_row
    assert "Активен" in admin_row
    assert "Заблокировать" not in admin_row
    assert admin_row.count(".2026 ") == 2
