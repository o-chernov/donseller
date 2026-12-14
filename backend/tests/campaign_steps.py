import asyncio
import uuid
from datetime import UTC, datetime

from fastapi.testclient import TestClient

from app.core.inn import is_valid_inn
from app.modules.seller_campaigns.features.award_places.service import award_places
from conftest import (
    add_product,
    category_id,
    city_id,
    confirm_email,
    create_trade_point,
    log_in,
    log_out,
    make_admin,
    new_photo_id,
    product_id_from,
    query,
    register,
    set_trade_point_status,
    trade_point_id_from,
)

# Шаги тестов городов и акций для продавцов: акция и места — прямо в базе
# (раздел админа проверяют свои тесты), активная точка, проход раздачи мест

CAMPAIGN_TITLE = "Среди первых"
BADGE_HINT = "Продавец был с Donseller с самого начала"
ADMIN_EMAIL = "admin@example.com"


# Один браузер на тест, вход переключается: второй TestClient запустил бы
# приложение в другом цикле событий, а пул соединений с базой у них общий.
# Админ входит; в первый раз — регистрируется
def sign_in_admin(client: TestClient) -> None:
    log_out(client)
    if query("SELECT 1 FROM users WHERE email = :email", email=ADMIN_EMAIL):
        log_in(client, email=ADMIN_EMAIL)
    else:
        register(client, email=ADMIN_EMAIL)
        make_admin(ADMIN_EMAIL)


def sign_in_seller(client: TestClient, email: str = "ivan@example.com") -> None:
    log_out(client)
    log_in(client, email=email)


# ИНН для тестов: «00» — такого кода региона нет, это не чьи-то данные.
# Контрольные цифры подбирает проверка самого сайта
def fake_inn(number: int) -> str:
    base = f"00{number:08d}"
    return next(
        inn for suffix in range(100) if is_valid_inn(inn := f"{base}{suffix:02d}")
    )


def set_city_stage(stage: str, name: str = "Донецк") -> None:
    query("UPDATE cities SET stage = :stage WHERE name = :name", stage=stage, name=name)


def set_activity_threshold(threshold: int) -> None:
    query("UPDATE product_categories SET activity_threshold = :threshold", threshold=threshold)


def insert_campaign(
    title: str = CAMPAIGN_TITLE,
    *,
    pro_months: int = 12,
    extra_benefits: str | None = None,
    badge_hint: str = BADGE_HINT,
) -> str:
    campaign_id = uuid.uuid4()
    query(
        "INSERT INTO seller_campaigns (id, title, badge_hint, extra_benefits, award_strategy,"
        " pro_months) VALUES (:id, :title, :badge_hint, :extra_benefits,"
        " 'first_active_trade_points', :pro_months)",
        id=campaign_id,
        title=title,
        badge_hint=badge_hint,
        extra_benefits=extra_benefits,
        pro_months=pro_months,
    )
    return str(campaign_id)


# Акция в городе. places — {название направления или None («любое»): мест}.
# started — раздача начата
def insert_run(
    campaign_id: str,
    places: dict[str | None, int],
    *,
    city: str = "Донецк",
    started: bool = True,
) -> str:
    run_id = uuid.uuid4()
    query(
        "INSERT INTO seller_campaign_runs (id, campaign_id, city_id, started_at)"
        " VALUES (:id, :campaign_id, :city_id, :started_at)",
        id=run_id,
        campaign_id=uuid.UUID(campaign_id),
        city_id=uuid.UUID(city_id(city)),
        started_at=datetime.now(UTC) if started else None,
    )
    for category_name, count in places.items():
        query(
            "INSERT INTO seller_campaign_places (id, run_id, category_id, places_count)"
            " VALUES (:id, :run_id, :category_id, :count)",
            id=uuid.uuid4(),
            run_id=run_id,
            category_id=uuid.UUID(category_id(category_name)) if category_name else None,
            count=count,
        )
    return str(run_id)


# Продавец с одобренной точкой; ИНН свой у каждого (одно место на ИНН).
# Регистрируется и остаётся вошедшим в client. Возвращает id точки
def approved_seller(
    client: TestClient,
    email: str,
    inn_number: int,
    *,
    city: str = "Донецк",
    categories: tuple[str, ...] = ("Сантехника",),
) -> str:
    log_out(client)
    register(client, email=email)
    confirm_email(email)
    response = create_trade_point(
        client,
        inn=fake_inn(inn_number),
        city_id=city_id(city),
        category_ids=[category_id(name) for name in categories],
    )
    trade_point_id = trade_point_id_from(response)
    set_trade_point_status(trade_point_id, "approved")
    return trade_point_id


# Одобренные товары с фото в направлении. Добавляются через сайт, поэтому
# город точки должен быть подключён
def add_approved_products(
    client: TestClient, trade_point_id: str, count: int, category: str = "Сантехника"
) -> list[str]:
    product_ids = [
        product_id_from(
            add_product(
                client,
                trade_point_id,
                photo_ids=[new_photo_id()],
                category_id=category_id(category),
            )
        )
        for _ in range(count)
    ]
    query(
        "UPDATE products SET moderation_status = 'approved' WHERE id = ANY(:ids)",
        ids=[uuid.UUID(product_id) for product_id in product_ids],
    )
    return product_ids


# Активная точка при пороге 1: одобрена, один одобренный товар с фото
def active_seller(client: TestClient, email: str, inn_number: int, **options: object) -> str:
    trade_point_id = approved_seller(client, email, inn_number, **options)  # type: ignore[arg-type]
    add_approved_products(client, trade_point_id, 1)
    return trade_point_id


# Проход раздачи мест — как его запускает воркер раз в минуту
def run_award_pass() -> int:
    return asyncio.run(award_places(datetime.now(UTC)))


# Выданные места: email продавца, акция, строка мест (направление или None)
def awarded_places() -> list[dict]:
    return [
        dict(row)
        for row in query(
            "SELECT u.email, c.title, cat.name AS category_name, a.inn, a.pro_months,"
            " a.trade_point_id FROM seller_campaign_awards a"
            " JOIN users u ON u.id = a.seller_id"
            " JOIN seller_campaigns c ON c.id = a.campaign_id"
            " JOIN seller_campaign_places p ON p.id = a.places_id"
            " LEFT JOIN product_categories cat ON cat.id = p.category_id"
            " ORDER BY a.awarded_at, u.email"
        )
    ]
