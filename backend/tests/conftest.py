import asyncio
import os
import tempfile
import uuid
from collections.abc import Iterator
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, NamedTuple

import asyncpg
import pytest
from dotenv import dotenv_values
from sqlalchemy.engine import make_url

# Тесты работают с отдельной базой donseller_test на том же сервере PostgreSQL,
# что и локальная база из .env. Адрес подменяем до импорта приложения:
# движок базы создаётся при импорте
TEST_DATABASE_NAME = "donseller_test"
_local_database_url = make_url(dotenv_values(".env")["DATABASE_URL"])
_test_database_url = _local_database_url.set(database=TEST_DATABASE_NAME)
os.environ["DATABASE_URL"] = _test_database_url.render_as_string(hide_password=False)

# Фото тестов — в своей временной папке, а не там, где фото разработчика.
# Папка исчезнет вместе с процессом
_media_directory = tempfile.TemporaryDirectory(
    prefix="donseller-test-media-", ignore_cleanup_errors=True
)
MEDIA_DIR = Path(_media_directory.name)
os.environ["FILE_STORAGE"] = "local"
os.environ["MEDIA_URL"] = "/media"
os.environ["LOCAL_MEDIA_DIR"] = str(MEDIA_DIR)

from alembic import command  # noqa: E402
from alembic.config import Config  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import text  # noqa: E402

from app.core.database import worker_session  # noqa: E402
from app.core.outbox import relay_outbox_events  # noqa: E402
from app.main import app  # noqa: E402
from app.modules.auth.features.change_password.service import (  # noqa: E402
    CODE_RESENDS_PER_USER,
    CURRENT_PASSWORD_CHECKS_PER_USER,
)
from app.modules.auth.features.confirm_email.pages import (  # noqa: E402
    CONFIRMATION_RESENDS_PER_USER,
)
from app.modules.auth.features.login.pages import LOGIN_ATTEMPTS_PER_IP  # noqa: E402
from app.modules.auth.features.password_reset.pages import (  # noqa: E402
    PASSWORD_RESET_REQUESTS_PER_IP,
)
from app.modules.auth.features.password_reset.service import (  # noqa: E402
    PASSWORD_RESET_EMAILS_PER_ADDRESS,
)
from app.modules.auth.features.register.pages import (  # noqa: E402
    REGISTRATION_ATTEMPTS_PER_IP,
)
from app.modules.auth.subscribers import (  # noqa: E402
    send_email_confirmation,
    send_password_change_code,
    send_password_changed_notice,
    send_password_reset_link,
)
from app.modules.seller_app.features.upload_photo.service import (  # noqa: E402
    PHOTO_UPLOADS_PER_SELLER,
)
from app.modules.seller_app.subscribers import (  # noqa: E402
    send_campaign_cancelled_notice,
    send_moderation_notice,
    send_place_awarded_notice,
)
from app.modules.site.features.reveal_phone.pages import PHONE_REVEALS_PER_IP  # noqa: E402
from app.worker import EVENT_SUBSCRIBERS  # noqa: E402

# Справочники (регионы, города, категории) заполняет миграция — их не очищаем,
# а возвращаем к исходному виду (_reset_database)
APPLICATION_TABLES = (
    "storefront_banners",
    "trade_point_phones",
    "phone_reveal_counts",
    "used_phone_reveal_actions",
    "seller_campaign_awards",
    "seller_campaign_places",
    "seller_campaign_runs",
    "seller_campaigns",
    "moderation_decisions",
    "product_photos",
    "products",
    "trade_point_categories",
    "trade_point_photos",
    "trade_points",
    "photos",
    "outbox_events",
    "password_change_requests",
    "password_reset_tokens",
    "personal_data_consents",
    "user_blocks",
    "user_sessions",
    "login_attempts",
    "users",
)
RATE_LIMITERS = (
    PHONE_REVEALS_PER_IP,
    CODE_RESENDS_PER_USER,
    CONFIRMATION_RESENDS_PER_USER,
    CURRENT_PASSWORD_CHECKS_PER_USER,
    LOGIN_ATTEMPTS_PER_IP,
    PASSWORD_RESET_REQUESTS_PER_IP,
    PASSWORD_RESET_EMAILS_PER_ADDRESS,
    PHOTO_UPLOADS_PER_SELLER,
    REGISTRATION_ATTEMPTS_PER_IP,
)
# Подписчики, которые отправляют письма: в тестах отправка подменяется
LETTER_SUBSCRIBER_MODULES = (
    send_campaign_cancelled_notice,
    send_email_confirmation,
    send_moderation_notice,
    send_place_awarded_notice,
    send_password_change_code,
    send_password_changed_notice,
    send_password_reset_link,
)

# Пароль, которого нет в списке популярных
GOOD_PASSWORD = "lantern-orange-2026"


# База для тестов создаётся заново на каждый прогон, схема — миграциями:
# так тесты проверяют и саму миграцию
async def _recreate_test_database() -> None:
    admin_url = _local_database_url.set(database="postgres")
    connection = await asyncpg.connect(admin_url.render_as_string(hide_password=False))
    try:
        await connection.execute(f'DROP DATABASE IF EXISTS "{TEST_DATABASE_NAME}" WITH (FORCE)')
        await connection.execute(f'CREATE DATABASE "{TEST_DATABASE_NAME}"')
    finally:
        await connection.close()


@pytest.fixture(scope="session", autouse=True)
def test_database() -> None:
    asyncio.run(_recreate_test_database())
    command.upgrade(Config("alembic.ini"), "head")


# Город тестов по умолчанию — Донецк, он подключён («Набор»): точки в нём
# проверяют. Остальные города — «Скоро», как после миграции
DEFAULT_TEST_CITY = "Донецк"
DEFAULT_ACTIVITY_THRESHOLD = 5


async def _reset_database() -> None:
    async with worker_session() as session:
        await session.execute(text(f"TRUNCATE {', '.join(APPLICATION_TABLES)} CASCADE"))
        await session.execute(
            text(
                "UPDATE cities SET stage = CASE WHEN name = :city THEN 'recruiting'"
                " ELSE 'soon' END, opening_date = NULL, vk_url = NULL, max_url = NULL"
            ),
            {"city": DEFAULT_TEST_CITY},
        )
        await session.execute(
            text("UPDATE product_categories SET activity_threshold = :threshold"),
            {"threshold": DEFAULT_ACTIVITY_THRESHOLD},
        )
        await session.commit()


# Каждый тест — с пустыми таблицами, исходными справочниками и обнулёнными
# лимитами
@pytest.fixture(autouse=True)
def clean_state() -> None:
    asyncio.run(_reset_database())
    for limiter in RATE_LIMITERS:
        limiter.reset()


# https: cookie с префиксом __Host- клиент, как и браузер, шлёт только по HTTPS
@pytest.fixture
def client() -> Iterator[TestClient]:
    with TestClient(app, base_url="https://testserver") as test_client:
        yield test_client


# Собирает со страницы атрибуты форм, полей, ссылок и meta-тегов
class PageParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.forms: list[dict[str, str | None]] = []
        self.inputs: list[dict[str, str | None]] = []
        self.links: list[str | None] = []
        self.metas: list[dict[str, str | None]] = []
        self.buttons: list[dict[str, str | None]] = []
        self.scripts: list[str | None] = []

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
        elif tag == "button":
            self.buttons.append(attributes)
        elif tag == "script":
            self.scripts.append(attributes.get("src"))


def parse_page(html: str) -> PageParser:
    page = PageParser()
    page.feed(html)
    return page


def find_input(page: PageParser, name: str) -> dict[str, str | None]:
    return next(field for field in page.inputs if field.get("name") == name)


def has_post_form(page: PageParser, action: str) -> bool:
    return any(
        form.get("method") == "post" and form.get("action") == action for form in page.forms
    )


# CSRF-токен со страницы с формой (cookie клиент запоминает сам)
def csrf_token_from(client: TestClient, path: str) -> str:
    page = parse_page(client.get(path).text)
    token = find_input(page, "csrf_token")["value"]
    assert token
    return token


def register(
    client: TestClient,
    email: str = "ivan@example.com",
    password: str = GOOD_PASSWORD,
    role: str = "seller",
    consent: bool = True,
):
    form = {
        "email": email,
        "password": password,
        "role": role,
        "csrf_token": csrf_token_from(client, "/register"),
    }
    if consent:
        form["personal_data_consent"] = "yes"
    return client.post("/register", data=form, follow_redirects=False)


def log_in(client: TestClient, email: str = "ivan@example.com", password: str = GOOD_PASSWORD):
    form = {"email": email, "password": password, "csrf_token": csrf_token_from(client, "/login")}
    return client.post("/login", data=form, follow_redirects=False)


def log_out(client: TestClient):
    form = {"csrf_token": csrf_token_from(client, "/account")}
    return client.post("/logout", data=form, follow_redirects=False)


# Запрос к тестовой базе из теста (у теста нет своего цикла событий)
def query(statement: str, **parameters: object) -> list:
    async def run() -> list:
        async with worker_session() as session:
            result = await session.execute(text(statement), parameters)
            rows = list(result.mappings()) if result.returns_rows else []
            await session.commit()
            return rows

    return asyncio.run(run())


def set_cookie_headers(response) -> list[str]:
    return response.headers.get_list("set-cookie")


# Роль admin при регистрации не выбрать: её назначают запросом в базе
def make_admin(email: str = "ivan@example.com") -> None:
    query("UPDATE users SET role = 'admin' WHERE email = :email", email=email)


# Войти с нужной ролью: продавец и покупатель регистрируются сами,
# админ — это продавец, которому роль поменяли в базе
def sign_in_as(client: TestClient, role: str, email: str = "ivan@example.com") -> None:
    register(client, email=email, role="seller" if role == "admin" else role)
    if role == "admin":
        make_admin(email)


def confirm_email(email: str = "ivan@example.com") -> None:
    query("UPDATE users SET is_email_verified = true WHERE email = :email", email=email)


# Id из справочников, которые заполняет миграция
def city_id(name: str = DEFAULT_TEST_CITY) -> str:
    return str(query("SELECT id FROM cities WHERE name = :name", name=name)[0]["id"])


def category_id(name: str = "Сантехника") -> str:
    return str(query("SELECT id FROM product_categories WHERE name = :name", name=name)[0]["id"])


WEEKDAY_CODES = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")

# ИНН для тестов: контрольные цифры верны, а код региона 00 не выдаётся —
# это точно не ИНН реального человека или организации
TEST_INN_12_DIGITS = "001234567887"
TEST_INN_10_DIGITS = "0012345673"


# Ссылка на точку: своя у каждой формы, чтобы точки разных продавцов
# в одном тесте не спорили за одну ссылку
def unique_slug() -> str:
    return f"tochka-test-{uuid.uuid4().hex[:8]}"


# Записать фото в базу без загрузки: файлов у него нет, но формам и правилам
# нужна только запись. Возвращает id
def insert_photo(
    uploaded_by: uuid.UUID | None,
    photo_id: uuid.UUID | None = None,
    width: int = 600,
    height: int = 600,
) -> str:
    photo_id = photo_id or uuid.uuid4()
    query(
        "INSERT INTO photos (id, uploaded_by, width, height, unused_since)"
        " VALUES (:id, :uploaded_by, :width, :height, now()) ON CONFLICT DO NOTHING",
        id=photo_id,
        uploaded_by=uploaded_by,
        width=width,
        height=height,
    )
    return str(photo_id)


# Кто вошёл последним — это и есть продавец, который отправит форму
def signed_in_user_id() -> uuid.UUID:
    return query("SELECT user_id FROM user_sessions ORDER BY created_at DESC LIMIT 1")[0]["user_id"]


# Постоянное фото вошедшего продавца: его id — id самого продавца. Форма
# с ним — это форма без новых фото: правка других полей не уйдёт из-за фото
# на повторную проверку
def own_photo_id() -> str:
    user_id = signed_in_user_id()
    return insert_photo(uploaded_by=user_id, photo_id=user_id)


# Новое фото вошедшего продавца
def new_photo_id(width: int = 600, height: int = 600) -> str:
    return insert_photo(uploaded_by=signed_in_user_id(), width=width, height=height)


# Форма точки: магазин новых товаров в Донецке, направление «Сантехника»,
# пн–сб 08:00–17:00, воскресенье выходной, продавец — ИП, одно фото
# без аватарки
def trade_point_form(**overrides: object) -> dict[str, object]:
    form: dict[str, object] = {
        "avatar_photo_id": "",
        "photo_ids": [own_photo_id()],
        "name": "Сантехника у Сергея",
        "slug": unique_slug(),
        "condition": "new",
        "category_ids": [category_id()],
        "kind": "store",
        "city_id": city_id(),
        "address": "ул. Артёма, 1",
        "location_details": "",
        "opening_hours_note": "",
        "payment_methods": ["cash", "card"],
        "description": "Унитазы, ванны и смесители в наличии и под заказ",
        "legal_status": "individual_entrepreneur",
        "inn": TEST_INN_12_DIGITS,
    }
    for weekday in WEEKDAY_CODES:
        if weekday == "sun":
            form[f"hours_{weekday}_closed"] = "yes"
        else:
            form[f"hours_{weekday}_opens"] = "08:00"
            form[f"hours_{weekday}_closes"] = "17:00"
    form.update(overrides)
    return form


def create_trade_point(client: TestClient, **overrides: object):
    form = trade_point_form(**overrides)
    form["csrf_token"] = csrf_token_from(client, "/account/settings")
    return client.post("/account/points/new", data=form, follow_redirects=False)


# Id точки из редиректа после создания: /account/points/<id>?notice=…
def trade_point_id_from(response) -> str:
    return response.headers["location"].split("?")[0].rsplit("/", 1)[1]


# Ссылка точки из базы: правка формы с той же ссылкой не меняет её
def trade_point_slug(trade_point_id: str) -> str:
    return query(
        "SELECT slug FROM trade_points WHERE id = :id", id=uuid.UUID(trade_point_id)
    )[0]["slug"]


def set_trade_point_status(trade_point_id: str, status: str) -> None:
    query(
        "UPDATE trade_points SET moderation_status = :status WHERE id = :id",
        status=status,
        id=uuid.UUID(trade_point_id),
    )


# Продавец с подтверждённым email и одобренной точкой. Возвращает id точки.
# Одобряет запросом в базе: тесты продавца не зависят от раздела «Проверка»
# и не тратят время на вход админа
def seller_with_approved_trade_point(client: TestClient, email: str = "ivan@example.com") -> str:
    register(client, email=email)
    confirm_email(email)
    trade_point_id = trade_point_id_from(create_trade_point(client))
    set_trade_point_status(trade_point_id, "approved")
    return trade_point_id


# Форма товара: новый унитаз за 12 500 ₽ за штуку, в наличии, одно фото,
# без отметки маркировки
def product_form(**overrides: object) -> dict[str, object]:
    form: dict[str, object] = {
        "photo_ids": [own_photo_id()],
        "name": "Унитаз-компакт Cersanit Parva",
        "condition": "new",
        "category_id": category_id(),
        "price": "12 500",
        "price_unit": "piece",
        "availability": "in_stock",
        "brand": "Cersanit",
        "origin": "Польша",
        "description": "Сиденье с микролифтом, выпуск в стену",
    }
    form.update(overrides)
    return form


def add_product(client: TestClient, trade_point_id: str, **overrides: object):
    form = product_form(**overrides)
    form["csrf_token"] = csrf_token_from(client, "/account/settings")
    return client.post(
        f"/account/points/{trade_point_id}/products/new", data=form, follow_redirects=False
    )


# Id товара из редиректа после добавления: …#product-<id>
def product_id_from(response) -> str:
    return response.headers["location"].rsplit("#product-", 1)[1]


# Письмо, которое подписчик отправил бы через SMTP
class Letter(NamedTuple):
    recipient: str
    subject: str
    text: str
    html: str


# Письма вместо SMTP: подписчики складывают их в список
@pytest.fixture
def sent_letters(monkeypatch: pytest.MonkeyPatch) -> list[Letter]:
    letters: list[Letter] = []

    def record(recipient: str, subject: str, text: str, html: str) -> None:
        letters.append(Letter(recipient, subject, text, html))

    for module in LETTER_SUBSCRIBER_MODULES:
        monkeypatch.setattr(module, "send_email", record)
    return letters


# Доставить события из outbox подписчикам прямо в тесте, без RabbitMQ.
# Ретранслятор только записывает вызовы, а задачи выполняются после него:
# внутри задачи свой asyncio.run, вложить его в ретранслятор нельзя
def deliver_outbox_events() -> None:
    calls: list[tuple[str, dict[str, Any]]] = []

    class CallRecorder:
        def __init__(self, event_name: str) -> None:
            self.event_name = event_name

        def apply_async(self, *, kwargs: dict[str, Any]) -> None:
            calls.append((self.event_name, kwargs))

    asyncio.run(
        relay_outbox_events({name: [CallRecorder(name)] for name in EVENT_SUBSCRIBERS})
    )
    for event_name, kwargs in calls:
        for task in EVENT_SUBSCRIBERS[event_name]:
            task(**kwargs)
