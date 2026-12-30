import asyncio
import uuid
from collections.abc import Iterator
from html.parser import HTMLParser
from typing import Any, NamedTuple

import asyncpg
import pytest
from alembic.config import Config
from fastapi.testclient import TestClient

# Задать тестовую БД и закрыть внешние подключения до первого импорта app.
from local_test_environment import LOCAL_DATABASE_URL, TEST_DATABASE_NAME
from local_test_environment import MEDIA_DIR as MEDIA_DIR  # noqa: PLC0414 — путь для тестов файлов
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from alembic import command
from app.core.database import worker_session
from app.core.outbox import relay_outbox_events
from app.main import app
from app.modules.auth.features.change_password.service import (
    CODE_RESENDS_PER_USER,
    CURRENT_PASSWORD_CHECKS_PER_USER,
)
from app.modules.auth.features.confirm_email.pages import (
    CONFIRMATION_RESENDS_PER_USER,
)
from app.modules.auth.features.login.pages import LOGIN_ATTEMPTS_PER_IP
from app.modules.auth.features.password_reset.pages import (
    PASSWORD_RESET_REQUESTS_PER_IP,
)
from app.modules.auth.features.password_reset.service import (
    PASSWORD_RESET_EMAILS_PER_ADDRESS,
)
from app.modules.auth.features.register.pages import (
    REGISTRATION_ATTEMPTS_PER_IP,
)
from app.modules.auth.subscribers import (
    send_email_confirmation,
    send_password_change_code,
    send_password_changed_notice,
    send_password_reset_link,
)
from app.modules.seller_app.features.read_photo_job.api import JOB_READS_PER_IP
from app.modules.seller_app.features.request_product_suggestion.api import (
    SUGGESTIONS_PER_IP,
)
from app.modules.seller_app.features.upload_photo.service import (
    PHOTO_UPLOADS_PER_SELLER,
)
from app.modules.seller_app.subscribers import (
    send_campaign_cancelled_notice,
    send_moderation_notice,
    send_place_awarded_notice,
)
from app.modules.site.features.reveal_phone.pages import PHONE_REVEALS_PER_IP
from app.worker import EVENT_SUBSCRIBERS

# Справочники (регионы, города, категории) заполняет миграция — их не очищаем,
# а возвращаем к исходному виду (_reset_database)
APPLICATION_TABLES = (
    "product_opinions",
    "photo_publications",
    "temporary_photo_files",
    "product_assistance_job_photos",
    "product_assistance_health",
    "product_assistance_job_recordings",
    "product_assistance_jobs",
    "product_assistance_project_usage",
    "product_assistance_seller_usage",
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
    JOB_READS_PER_IP,
    SUGGESTIONS_PER_IP,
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
    admin_url = LOCAL_DATABASE_URL.set(database="postgres")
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
        await session.execute(text(
            "UPDATE product_opinion_settings SET version=1, enabled=false, model='yandex_flash', daily_limit=0"
        ))
        await session.execute(text(
            "UPDATE product_assistance_settings SET version=1, enabled=false, fills=0, "
            "descriptions=0, transcriptions=0, model='primary', quality='standard', "
            "provider='deepseek', fallback_model=NULL, failure_threshold=2, "
            "failure_window_seconds=60, pause_seconds=60, "
            "style='neutral', target_length=180, additional_instruction=''"
        ))
        await session.execute(text(
            "UPDATE product_assistance_policies SET photo_allowed=true, daily_fill_limit=0, "
            "max_photos=CASE WHEN tariff='free' THEN 1 ELSE 5 END, voice_allowed=(tariff='pro'), "
            "max_photos_with_voice=CASE WHEN tariff='free' THEN 1 ELSE 2 END"
        ))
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


async def wait_until_blocked(holder: AsyncSession, task: asyncio.Task) -> None:
    """Дождаться реального ожидания блокировки без предположений о скорости БД."""
    blocked = text(
        "SELECT EXISTS (SELECT 1 FROM pg_stat_activity WHERE datname=current_database() "
        "AND pg_backend_pid() = ANY(pg_blocking_pids(pid)))"
    )
    while not task.done() and not await holder.scalar(blocked):
        await holder.execute(text("SELECT pg_stat_clear_snapshot()"))
        await asyncio.sleep(0.01)
    assert not task.done()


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


def approved_content(kind: str, item_id: str | uuid.UUID, requested_at: str) -> dict:
    """Проверить единственное решение об этой версии и вернуть снимок из журнала."""
    decision, = query(
        "SELECT checked_content, moderation_requested_at, verdict FROM moderation_decisions "
        "WHERE item_kind=:kind AND item_id=:id", kind=kind, id=uuid.UUID(str(item_id)),
    )
    assert decision["verdict"] == "approved"
    assert decision["moderation_requested_at"].isoformat() == requested_at
    return decision["checked_content"]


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
