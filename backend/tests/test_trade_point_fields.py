import uuid

import pytest
from fastapi.testclient import TestClient

from app.modules.seller_app.features.create_trade_point import service as create_service
from app.modules.seller_app.features.edit_trade_point import service as edit_service
from conftest import (
    TEST_INN_10_DIGITS,
    TEST_INN_12_DIGITS,
    category_id,
    confirm_email,
    create_trade_point,
    csrf_token_from,
    log_out,
    parse_page,
    query,
    register,
    seller_with_approved_trade_point,
    trade_point_form,
    trade_point_id_from,
    trade_point_slug,
)

# Поля точки: ссылка на сайте, какие товары продаёт (только новые), направления,
# обязательное описание, статус продавца и ИНН. Что из них отправляет точку
# на повторную проверку и что видно в шапке

SELLER_EMAIL = "ivan@example.com"
OTHER_SELLER_EMAIL = "olga@example.com"


def _seller_with_confirmed_email(client: TestClient, email: str = SELLER_EMAIL) -> None:
    register(client, email=email)
    confirm_email(email)


def _trade_point_count() -> int:
    return len(query("SELECT id FROM trade_points"))


def _status(trade_point_id: str) -> str:
    return query(
        "SELECT moderation_status FROM trade_points WHERE id = :id", id=uuid.UUID(trade_point_id)
    )[0]["moderation_status"]


def _category_names(trade_point_id: str) -> list[str]:
    rows = query(
        "SELECT c.name FROM trade_point_categories tc"
        " JOIN product_categories c ON c.id = tc.category_id"
        " WHERE tc.trade_point_id = :id ORDER BY c.position",
        id=uuid.UUID(trade_point_id),
    )
    return [row["name"] for row in rows]


# Поля формы из параметров теста. Направления в параметрах — названиями:
# id категорий есть только в базе, а её ещё нет, когда pytest собирает тесты
def _form_fields(overrides: dict[str, object]) -> dict[str, object]:
    fields = dict(overrides)
    names = fields.pop("category_names", None)
    if names is not None:
        fields["category_ids"] = [category_id(name) for name in names]  # type: ignore[union-attr]
    return fields


# Правка формой: ссылка — прежняя, если тест не меняет её сам
def _edit(client: TestClient, trade_point_id: str, **overrides: object):
    form = trade_point_form(**{"slug": trade_point_slug(trade_point_id), **overrides})
    form["csrf_token"] = csrf_token_from(client, "/account/settings")
    return client.post(
        f"/account/points/{trade_point_id}/edit", data=form, follow_redirects=False
    )


def test_new_trade_point_form_has_new_fields(client: TestClient) -> None:
    _seller_with_confirmed_email(client)

    html = client.get("/account/points/new").text
    page = parse_page(html)

    assert "donseller.ru/" in html
    assert {field["value"] for field in page.inputs if field.get("name") == "condition"} == {
        "new",
        "used",
    }
    # Состояние выбирают сами: ни одна вкладка не выбрана заранее
    assert not any(
        "checked" in field for field in page.inputs if field.get("name") == "condition"
    )
    assert len([field for field in page.inputs if field.get("name") == "category_ids"]) == 19
    assert {field["value"] for field in page.inputs if field.get("name") == "legal_status"} == {
        "individual_entrepreneur",
        "organization",
        "self_employed",
    }
    assert "Только товары своего изготовления" in html
    assert "ИНН увидят покупатели на странице точки" in html
    # Подсказка ссылки — только при создании
    assert 'data-slug-source="slug"' in html
    for script in ("trade-point-slug.js", "blocked-choice.js", "choice-limit.js"):
        assert any(src and src.endswith(script) for src in page.scripts)
    # Кнопки «Как в понедельник» больше нет
    assert "Как в понедельник" not in html


def test_trade_point_with_all_fields_is_created(client: TestClient) -> None:
    _seller_with_confirmed_email(client)

    response = create_trade_point(
        client,
        slug="  Mebel-Na-Mira ",
        category_ids=[category_id("Мебель"), category_id("Сантехника")],
        legal_status="organization",
        inn=TEST_INN_10_DIGITS,
    )

    assert response.status_code == 303
    trade_point_id = trade_point_id_from(response)
    [trade_point] = query(
        "SELECT slug, goods_condition, legal_status, inn, description FROM trade_points"
    )
    assert trade_point == {
        "slug": "mebel-na-mira",
        "goods_condition": "new",
        "legal_status": "organization",
        "inn": TEST_INN_10_DIGITS,
        "description": "Унитазы, ванны и смесители в наличии и под заказ",
    }
    # Направления — в порядке списка категорий
    assert _category_names(trade_point_id) == ["Мебель", "Сантехника"]


def test_used_goods_trade_point_is_not_created(client: TestClient) -> None:
    _seller_with_confirmed_email(client)

    response = create_trade_point(client, condition="used")

    assert response.status_code == 400
    assert "Сейчас на Donseller можно продавать только новые товары" in response.text
    # Объяснение с контактами — в форме, «Б/у» остаётся выбранным
    assert "можно открыть только точку, где продаются новые товары" in response.text
    assert "mailto:" in response.text
    used = next(
        field
        for field in parse_page(response.text).inputs
        if field.get("name") == "condition" and field.get("value") == "used"
    )
    assert "checked" in used
    assert "data-blocked-choice" in used
    assert _trade_point_count() == 0


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"slug": "ab"}, "Ссылка — от 3 до 40 символов"),
        ({"slug": "мой-магазин"}, "Ссылка — от 3 до 40 символов"),
        ({"slug": "catalog"}, "Эта ссылка уже занята"),
        ({"slug": "donseller-official"}, "Эта ссылка уже занята"),
        ({"category_names": []}, "Отметьте от 1 до 3 направлений"),
        (
            {"category_names": ["Мебель", "Обувь", "Одежда", "Другое"]},
            "Отметьте от 1 до 3 направлений",
        ),
        ({"category_ids": [str(uuid.uuid4())]}, "Отметьте от 1 до 3 направлений"),
        ({"description": "Сантехника"}, "Опишите точку: от 20 до 1000 символов"),
        ({"legal_status": ""}, "Выберите статус продавца"),
        ({"inn": "001234567888"}, "Проверьте ИНН: нужно 12 цифр без ошибок"),
        (
            {"legal_status": "organization", "inn": TEST_INN_12_DIGITS},
            "Проверьте ИНН: нужно 10 цифр без ошибок",
        ),
    ],
    ids=[
        "short-slug",
        "cyrillic-slug",
        "site-section",
        "brand-inside",
        "no-categories",
        "four-categories",
        "unknown-category",
        "short-description",
        "no-legal-status",
        "inn-checksum",
        "inn-length-for-organization",
    ],
)
def test_wrong_new_fields_are_explained(
    client: TestClient, overrides: dict[str, object], message: str
) -> None:
    _seller_with_confirmed_email(client)

    response = create_trade_point(client, **_form_fields(overrides))

    assert response.status_code == 400
    assert message in response.text
    assert _trade_point_count() == 0


def test_slug_of_other_trade_point_is_taken(client: TestClient) -> None:
    _seller_with_confirmed_email(client, OTHER_SELLER_EMAIL)
    create_trade_point(client, slug="mebel-donetsk")
    log_out(client)
    _seller_with_confirmed_email(client)

    response = create_trade_point(client, slug="Mebel-Donetsk")

    assert response.status_code == 400
    assert "Эта ссылка уже занята" in response.text
    assert _trade_point_count() == 1


# Два продавца сохраняют одну ссылку одновременно: проверка до записи у обоих
# прошла, второго ловит UNIQUE в базе. Проверку до записи подменяем — так
# сработает именно UNIQUE. Продавец видит ошибку поля, а не ошибку 500
def test_slug_taken_at_the_same_moment_is_explained(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _seller_with_confirmed_email(client, OTHER_SELLER_EMAIL)
    create_trade_point(client, slug="mebel-donetsk")
    log_out(client)
    _seller_with_confirmed_email(client)
    real_check = create_service.ensure_slug_free
    checked_slugs: list[str] = []

    async def check_only_after_rollback(session, slug, except_trade_point_id) -> None:
        checked_slugs.append(slug)
        if len(checked_slugs) > 1:
            await real_check(session, slug, except_trade_point_id)

    monkeypatch.setattr(create_service, "ensure_slug_free", check_only_after_rollback)

    response = create_trade_point(client, slug="mebel-donetsk")

    assert response.status_code == 400
    assert "Эта ссылка уже занята" in response.text
    assert checked_slugs == ["mebel-donetsk", "mebel-donetsk"]
    assert _trade_point_count() == 1


# То же при правке: блокировка точки и страница с ошибкой не страдают
def test_slug_taken_at_the_same_moment_on_edit_is_explained(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _seller_with_confirmed_email(client, OTHER_SELLER_EMAIL)
    create_trade_point(client, slug="mebel-donetsk")
    log_out(client)
    trade_point_id = seller_with_approved_trade_point(client)
    real_check = edit_service.ensure_slug_free
    checked_slugs: list[str] = []

    async def check_only_after_rollback(session, slug, except_trade_point_id) -> None:
        checked_slugs.append(slug)
        if len(checked_slugs) > 1:
            await real_check(session, slug, except_trade_point_id)

    monkeypatch.setattr(edit_service, "ensure_slug_free", check_only_after_rollback)

    response = _edit(client, trade_point_id, slug="mebel-donetsk")

    assert response.status_code == 400
    assert "Эта ссылка уже занята" in response.text
    assert checked_slugs == ["mebel-donetsk", "mebel-donetsk"]
    assert trade_point_slug(trade_point_id) != "mebel-donetsk"
    assert _status(trade_point_id) == "approved"


@pytest.mark.parametrize(
    "overrides",
    [
        {"slug": "santehnika-donetsk"},
        {"category_names": ["Сантехника", "Строительство и ремонт"]},
        {"legal_status": "organization", "inn": TEST_INN_10_DIGITS},
    ],
    ids=["slug", "categories", "inn"],
)
def test_slug_categories_and_inn_change_sends_to_moderation_again(
    client: TestClient, overrides: dict[str, object]
) -> None:
    trade_point_id = seller_with_approved_trade_point(client)

    response = _edit(client, trade_point_id, **_form_fields(overrides))

    assert response.headers["location"] == (
        f"/account/points/{trade_point_id}?notice=trade_point_resubmitted"
    )
    assert _status(trade_point_id) == "pending"


def test_saving_same_slug_keeps_approval(client: TestClient) -> None:
    trade_point_id = seller_with_approved_trade_point(client)

    response = _edit(client, trade_point_id, slug=trade_point_slug(trade_point_id).upper())

    assert response.headers["location"] == f"/account/points/{trade_point_id}?notice=trade_point_saved"
    assert _status(trade_point_id) == "approved"


def test_edit_form_is_filled_with_new_fields(client: TestClient) -> None:
    trade_point_id = seller_with_approved_trade_point(client)

    html = client.get(f"/account/points/{trade_point_id}/edit").text
    page = parse_page(html)
    fields = {
        field.get("name"): field
        for field in page.inputs
        if "checked" in field or field.get("type") not in ("radio", "checkbox")
    }

    assert fields["slug"]["value"] == trade_point_slug(trade_point_id)
    assert fields["condition"]["value"] == "new"
    assert fields["category_ids"]["value"] == category_id("Сантехника")
    assert fields["legal_status"]["value"] == "individual_entrepreneur"
    assert fields["inn"]["value"] == TEST_INN_12_DIGITS
    # Ссылку при правке не подставляем из названия: она уже опубликована
    assert "data-slug-source" not in html
    assert "ссылки, города, адреса, места, примечания, описания, направлений, статуса и ИНН" in html


def test_trade_point_header_shows_categories_link_and_seller(client: TestClient) -> None:
    trade_point_id = seller_with_approved_trade_point(client)

    html = client.get(f"/account/points/{trade_point_id}").text

    assert "Направления: Сантехника" in html
    assert f"Ссылка: donseller.ru/{trade_point_slug(trade_point_id)}" in html
    assert "заработает вместе с каталогом для покупателей" in html
    assert f"ИП · ИНН {TEST_INN_12_DIGITS}" in html


def test_deleted_trade_point_takes_its_categories_along(client: TestClient) -> None:
    trade_point_id = seller_with_approved_trade_point(client)

    client.post(
        f"/account/points/{trade_point_id}/delete",
        data={"csrf_token": csrf_token_from(client, "/account/settings")},
    )

    assert query("SELECT trade_point_id FROM trade_point_categories") == []


# Пользователя удаляет база (каскад users → trade_points): строки направлений
# уходят тем же каскадом, иначе удаление упало бы
def test_deleting_seller_in_database_removes_categories(client: TestClient) -> None:
    seller_with_approved_trade_point(client)

    query("DELETE FROM users WHERE email = :email", email=SELLER_EMAIL)

    assert query("SELECT trade_point_id FROM trade_point_categories") == []
