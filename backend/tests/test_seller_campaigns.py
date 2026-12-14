import asyncio
import uuid
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.templating import templates
from app.modules.catalog.domain.trade_point import TradePoint
from app.modules.seller_campaigns.domain.award_planning import plan_awards
from app.modules.seller_campaigns.domain.award_strategy import (
    AWARD_STRATEGIES,
    AwardStrategy,
    AwardStrategyKey,
    PlaceCandidate,
)
from app.modules.seller_campaigns.domain.campaign_award import CampaignHolders
from app.modules.seller_campaigns.domain.campaign_run import CampaignRunState, SellerCampaignPlaces
from app.modules.seller_campaigns.features.award_places.service import award_places
from campaign_steps import (
    BADGE_HINT,
    CAMPAIGN_TITLE,
    active_seller,
    add_approved_products,
    approved_seller,
    awarded_places,
    fake_inn,
    insert_campaign,
    insert_run,
    run_award_pass,
    set_activity_threshold,
    set_city_stage,
    sign_in_admin,
    sign_in_seller,
)
from conftest import (
    Letter,
    category_id,
    city_id,
    csrf_token_from,
    deliver_outbox_events,
    parse_page,
    query,
)

# Акции для продавцов: форма акции, акция в городе (места, начало, пауза,
# завершение), раздача мест, письмо и значок

CAMPAIGNS = "/account/cities/campaigns"


@pytest.fixture(autouse=True)
def one_product_is_enough() -> None:
    set_activity_threshold(1)


def _post(client: TestClient, path: str, **fields: object):
    data = {"csrf_token": csrf_token_from(client, "/account/settings"), **fields}
    return client.post(path, data=data, follow_redirects=False)


def _city_path(name: str = "Донецк") -> str:
    return f"/account/cities/{city_id(name)}"


def _campaign_form(**overrides: object) -> dict[str, object]:
    form: dict[str, object] = {
        "title": CAMPAIGN_TITLE,
        "badge_hint": BADGE_HINT,
        "award_strategy": "first_active_trade_points",
        "pro_months": "12",
        "extra_benefits": "",
    }
    form.update(overrides)
    return form


def _run() -> dict:
    return dict(
        query(
            "SELECT id, started_at, paused_at, pause_note, finished_at FROM seller_campaign_runs"
        )[0]
    )


def _places() -> dict[str | None, int]:
    return {
        row["name"]: row["places_count"]
        for row in query(
            "SELECT c.name, p.places_count FROM seller_campaign_places p"
            " LEFT JOIN product_categories c ON c.id = p.category_id"
        )
    }


# Форма акции


def test_new_campaign_form_has_defaults(client: TestClient) -> None:
    sign_in_admin(client)

    page = parse_page(client.get(f"{CAMPAIGNS}/new").text)

    assert next(field for field in page.inputs if field.get("name") == "pro_months")["value"] == "12"
    strategies = [field for field in page.inputs if field.get("name") == "award_strategy"]
    assert [field["value"] for field in strategies] == ["first_active_trade_points"]
    assert "checked" in strategies[0]


def test_admin_creates_and_edits_campaign(client: TestClient) -> None:
    sign_in_admin(client)

    response = _post(
        client,
        f"{CAMPAIGNS}/new",
        **_campaign_form(extra_benefits="Скидка на Pro навсегда\n\n  Место в подборке  "),
    )

    assert response.headers["location"] == f"{CAMPAIGNS}?notice=campaign_created"
    row = query("SELECT id, title, badge_hint, extra_benefits, pro_months FROM seller_campaigns")[0]
    assert row["title"] == CAMPAIGN_TITLE
    assert row["badge_hint"] == BADGE_HINT
    # Пустые строки между пунктами убираются
    assert row["extra_benefits"] == "Скидка на Pro навсегда\nМесто в подборке"
    assert row["pro_months"] == 12
    listing = client.get(CAMPAIGNS).text
    assert "Ни в одном городе" in listing
    assert "Место в подборке" in listing

    response = _post(
        client, f"{CAMPAIGNS}/{row['id']}", **_campaign_form(title="Первые продавцы", pro_months="0")
    )

    assert response.headers["location"] == f"{CAMPAIGNS}?notice=campaign_saved"
    row = query("SELECT title, pro_months FROM seller_campaigns")[0]
    assert row == {"title": "Первые продавцы", "pro_months": 0}
    assert "без Pro" in client.get(CAMPAIGNS).text


def test_wrong_campaign_fields_are_all_reported(client: TestClient) -> None:
    sign_in_admin(client)

    response = _post(
        client,
        f"{CAMPAIGNS}/new",
        **_campaign_form(
            title="А",
            badge_hint="Кор",
            award_strategy="everyone",
            pro_months="37",
            extra_benefits="\n".join(f"Пункт {number}" for number in range(7)),
        ),
    )

    assert response.status_code == 400
    for message in (
        "Название — от 2 до 40 символов",
        "Подсказка к значку — от 5 до 160 символов",
        "Выберите, кому достаётся место",
        "Срок Pro — целое число месяцев от 0 до 36",
        "Не больше 6 пунктов и 600 символов",
    ):
        assert message in response.text
    assert query("SELECT count(*) AS count FROM seller_campaigns")[0]["count"] == 0


def test_unknown_campaign_shows_the_list(client: TestClient) -> None:
    sign_in_admin(client)

    response = client.get(f"{CAMPAIGNS}/{uuid.uuid4()}")

    assert response.status_code == 404
    assert "Такой акции нет" in response.text


# Акция в городе


def test_admin_connects_campaign_with_places(client: TestClient) -> None:
    campaign_id = insert_campaign()
    sign_in_admin(client)

    response = _post(
        client,
        f"{_city_path()}/campaigns",
        campaign_id=campaign_id,
        places_any="50",
        **{f"places_{category_id('Мебель')}": "10"},
    )

    assert response.headers["location"].startswith(
        f"{_city_path()}?notice=campaign_connected"
    )
    assert _places() == {None: 50, "Мебель": 10}
    page = client.get(_city_path()).text
    assert "подготовлена" in page
    assert "занято 0 из 60" in page

    # Повтор (двойное нажатие) — правка мест той же акции, без второй записи
    _post(client, f"{_city_path()}/campaigns", campaign_id=campaign_id, places_any="40")
    assert _places() == {None: 40}
    assert query("SELECT count(*) AS count FROM seller_campaign_runs")[0]["count"] == 1


@pytest.mark.parametrize(
    ("places", "message"),
    [
        ({}, "Укажите, сколько мест"),
        ({"places_any": "0"}, "Укажите, сколько мест"),
        ({"places_any": "1001"}, "Мест в строке — целое число от 0 до 1000"),
        ({"places_any": "-1"}, "Мест в строке — целое число от 0 до 1000"),
        ({"places_any": "два"}, "Мест в строке — целое число от 0 до 1000"),
    ],
)
def test_wrong_places_are_rejected(
    client: TestClient, places: dict[str, str], message: str
) -> None:
    campaign_id = insert_campaign()
    sign_in_admin(client)

    response = _post(client, f"{_city_path()}/campaigns", campaign_id=campaign_id, **places)

    assert response.status_code == 400
    assert message in response.text
    assert query("SELECT count(*) AS count FROM seller_campaign_runs")[0]["count"] == 0


def test_campaign_is_required_to_connect(client: TestClient) -> None:
    sign_in_admin(client)

    response = _post(client, f"{_city_path()}/campaigns", places_any="5")

    assert response.status_code == 400
    assert "Выберите акцию" in response.text


# Мест меньше, чем уже выдано, не оставить: обещанное не отнимается
def test_places_cannot_go_below_taken(client: TestClient) -> None:
    run_id = insert_run(insert_campaign(), {None: 5})
    active_seller(client, "ivan@example.com", 1)
    run_award_pass()
    sign_in_admin(client)

    response = _post(client, f"{_city_path()}/campaigns/{run_id}/places", places_any="0")
    assert response.status_code == 400
    assert "Укажите, сколько мест" in response.text

    response = _post(
        client,
        f"{_city_path()}/campaigns/{run_id}/places",
        places_any="",
        **{f"places_{category_id('Мебель')}": "3"},
    )
    assert response.status_code == 400
    assert "Любое направление: занято 1, меньше оставить нельзя" in response.text
    assert _places() == {None: 5}

    response = _post(client, f"{_city_path()}/campaigns/{run_id}/places", places_any="1")
    assert response.status_code == 303
    assert _places() == {None: 1}


def test_start_only_in_connected_city(client: TestClient) -> None:
    run_id = insert_run(insert_campaign(), {None: 5}, city="Горловка", started=False)
    sign_in_admin(client)
    assert "Начать раздачу можно, когда город в «Наборе»" in client.get(_city_path("Горловка")).text

    response = _post(client, f"{_city_path('Горловка')}/campaigns/{run_id}/start")

    assert response.status_code == 409
    assert "Раздачу можно начать, когда город в «Наборе»" in response.text
    assert _run()["started_at"] is None


# Окно «Начать раздачу» говорит, сколько точек уже подходит
def test_start_window_counts_ready_points(client: TestClient) -> None:
    insert_run(insert_campaign(), {None: 5}, started=False)
    active_seller(client, "ivan@example.com", 1)
    active_seller(client, "petr@example.com", 2)
    approved_seller(client, "oleg@example.com", 3)
    sign_in_admin(client)

    assert "Уже подходят: 2 точки." in client.get(_city_path()).text


def test_start_pause_continue_finish(client: TestClient) -> None:
    run_id = insert_run(insert_campaign(), {None: 5}, started=False)
    run_path = f"{_city_path()}/campaigns/{run_id}"
    sign_in_admin(client)

    assert _post(client, f"{run_path}/start").status_code == 303
    started_at = _run()["started_at"]
    assert started_at is not None
    # Повтор ничего не меняет
    _post(client, f"{run_path}/start")
    assert _run()["started_at"] == started_at

    response = _post(client, f"{run_path}/pause", note="Раздачу продолжим 15 января")
    assert response.headers["location"].startswith(f"{_city_path()}?notice=campaign_paused")
    assert _run()["pause_note"] == "Раздачу продолжим 15 января"
    # Повтор с пустым полем (двойное нажатие, старая страница) пояснение не стирает
    assert _post(client, f"{run_path}/pause", note="").status_code == 303
    assert _run()["pause_note"] == "Раздачу продолжим 15 января"
    landing = client.get("/donetsk").text
    assert "Раздача мест приостановлена" in landing
    assert "Раздачу продолжим 15 января" in landing

    _post(client, f"{run_path}/continue")
    run = _run()
    assert run["paused_at"] is None
    assert run["pause_note"] is None
    assert "Раздача мест приостановлена" not in client.get("/donetsk").text

    _post(client, f"{run_path}/finish")
    assert _run()["finished_at"] is not None
    assert "Акция «Среди первых»" not in client.get("/donetsk").text
    assert _post(client, f"{run_path}/finish").status_code == 303

    # Завершённую не начать и не поставить на паузу
    for action in ("start", "pause"):
        response = _post(client, f"{run_path}/{action}")
        assert response.status_code == 409
        assert "Акция в городе уже в другом состоянии" in response.text


# Пояснение к паузе меняют отдельной кнопкой и только на паузе
def test_pause_note_is_changed_only_on_pause(client: TestClient) -> None:
    run_id = insert_run(insert_campaign(), {None: 5})
    run_path = f"{_city_path()}/campaigns/{run_id}"
    sign_in_admin(client)

    response = _post(client, f"{run_path}/pause-note", note="Раньше паузы")
    assert response.status_code == 409
    assert _run()["pause_note"] is None

    _post(client, f"{run_path}/pause", note="Продолжим 15 января")
    page = parse_page(client.get(_city_path()).text)
    assert any(form.get("action") == f"{run_path}/pause-note" for form in page.forms)

    response = _post(client, f"{run_path}/pause-note", note="Продолжим 20 января")
    assert response.headers["location"].startswith(f"{_city_path()}?notice=pause_note_saved")
    assert _run()["pause_note"] == "Продолжим 20 января"
    assert "Продолжим 20 января" in client.get("/donetsk").text

    # Пустое — пояснения нет, пауза остаётся
    _post(client, f"{run_path}/pause-note", note="")
    run = _run()
    assert run["pause_note"] is None
    assert run["paused_at"] is not None


def test_pause_note_is_limited(client: TestClient) -> None:
    run_id = insert_run(insert_campaign(), {None: 5})
    sign_in_admin(client)

    response = _post(client, f"{_city_path()}/campaigns/{run_id}/pause", note="я" * 301)

    assert response.status_code == 400
    assert "Пояснение — не длиннее 300 символов" in response.text
    assert _run()["paused_at"] is None


def test_prepared_campaign_is_removed_from_city(client: TestClient) -> None:
    campaign_id = insert_campaign()
    run_id = insert_run(campaign_id, {None: 5}, started=False)
    run_path = f"{_city_path()}/campaigns/{run_id}"
    sign_in_admin(client)

    response = _post(client, f"{run_path}/remove")

    assert response.headers["location"].startswith(f"{_city_path()}?notice=campaign_removed")
    assert query("SELECT count(*) AS count FROM seller_campaign_runs")[0]["count"] == 0
    assert query("SELECT count(*) AS count FROM seller_campaigns")[0]["count"] == 1
    # Повтор — без ошибки
    assert _post(client, f"{run_path}/remove").status_code == 303


def test_started_campaign_is_not_removed(client: TestClient) -> None:
    run_id = insert_run(insert_campaign(), {None: 5})
    sign_in_admin(client)

    response = _post(client, f"{_city_path()}/campaigns/{run_id}/remove")

    assert response.status_code == 409
    assert query("SELECT count(*) AS count FROM seller_campaign_runs")[0]["count"] == 1


# Акция другого города по адресу этого — «не найдена», ничего не меняется
def test_run_of_another_city_is_not_found(client: TestClient) -> None:
    run_id = insert_run(insert_campaign(), {None: 5})
    sign_in_admin(client)

    response = _post(client, f"{_city_path('Горловка')}/campaigns/{run_id}/pause")

    assert response.status_code == 404
    assert _run()["paused_at"] is None


# Раздача мест


def test_places_go_to_first_active_points(client: TestClient) -> None:
    insert_run(insert_campaign(), {None: 2})
    active_seller(client, "ivan@example.com", 1)
    active_seller(client, "petr@example.com", 2)
    active_seller(client, "oleg@example.com", 3)
    approved_seller(client, "anna@example.com", 4)

    assert run_award_pass() == 2

    assert [row["email"] for row in awarded_places()] == ["ivan@example.com", "petr@example.com"]
    # Второй проход ничего не добавляет
    assert run_award_pass() == 0


# Сначала строка направления точки, потом «любое направление»
def test_direction_line_is_used_before_any(client: TestClient) -> None:
    insert_run(insert_campaign(), {"Мебель": 1, None: 1})
    active_seller(client, "ivan@example.com", 1)
    furniture = approved_seller(client, "petr@example.com", 2, categories=("Мебель",))
    add_approved_products(client, furniture, 1, "Мебель")
    late_furniture = approved_seller(client, "oleg@example.com", 3, categories=("Мебель",))
    add_approved_products(client, late_furniture, 1, "Мебель")

    run_award_pass()

    assert {row["email"]: row["category_name"] for row in awarded_places()} == {
        "ivan@example.com": None,
        "petr@example.com": "Мебель",
    }


# Один ИНН — одно место в акции, во всех городах
def test_one_place_per_inn_in_all_cities(client: TestClient) -> None:
    set_city_stage("recruiting", "Горловка")
    campaign_id = insert_campaign()
    insert_run(campaign_id, {None: 5})
    insert_run(campaign_id, {None: 5}, city="Горловка")
    active_seller(client, "ivan@example.com", 1)
    active_seller(client, "petr@example.com", 1, city="Горловка")

    run_award_pass()

    assert [row["email"] for row in awarded_places()] == ["ivan@example.com"]


def test_point_without_inn_gets_no_place(client: TestClient) -> None:
    insert_run(insert_campaign(), {None: 5})
    active_seller(client, "ivan@example.com", 1)
    query("UPDATE trade_points SET inn = NULL, legal_status = NULL")

    assert run_award_pass() == 0
    sign_in_seller(client)
    assert "Укажите ИНН в данных точки" in client.get("/account/points", follow_redirects=True).text


@pytest.mark.parametrize("state", ["prepared", "paused", "finished"])
def test_only_running_campaign_awards(client: TestClient, state: str) -> None:
    insert_run(insert_campaign(), {None: 5}, started=state != "prepared")
    if state == "paused":
        query("UPDATE seller_campaign_runs SET paused_at = now()")
    elif state == "finished":
        query("UPDATE seller_campaign_runs SET finished_at = now()")
    active_seller(client, "ivan@example.com", 1)

    assert run_award_pass() == 0


# Две акции в городе раздают места независимо: пауза одной не трогает другую
def test_two_campaigns_in_city_are_independent(client: TestClient) -> None:
    insert_run(insert_campaign(), {None: 5})
    insert_run(insert_campaign("Мебельный месяц"), {None: 5})
    query(
        "UPDATE seller_campaign_runs SET paused_at = now() WHERE campaign_id ="
        " (SELECT id FROM seller_campaigns WHERE title = 'Мебельный месяц')"
    )
    active_seller(client, "ivan@example.com", 1)

    assert run_award_pass() == 1
    assert [row["title"] for row in awarded_places()] == [CAMPAIGN_TITLE]

    query("UPDATE seller_campaign_runs SET paused_at = NULL")
    assert run_award_pass() == 1
    assert sorted(row["title"] for row in awarded_places()) == ["Мебельный месяц", CAMPAIGN_TITLE]


# Место навсегда: новый порог его не отнимает, правка акции не меняет обещанного
def test_place_stays_after_threshold_and_campaign_changes(client: TestClient) -> None:
    campaign_id = insert_campaign()
    insert_run(campaign_id, {None: 5})
    active_seller(client, "ivan@example.com", 1)
    run_award_pass()

    set_activity_threshold(10)
    query(
        "UPDATE seller_campaigns SET pro_months = 3, title = 'Первые' WHERE id = :id",
        id=uuid.UUID(campaign_id),
    )
    run_award_pass()

    places = awarded_places()
    assert len(places) == 1
    assert places[0]["pro_months"] == 12
    assert places[0]["title"] == "Первые"


# Двое на последнее место, и два прохода раздачи сразу: место получит один
def test_last_place_is_given_once_when_passes_overlap(client: TestClient) -> None:
    insert_run(insert_campaign(), {None: 1})
    active_seller(client, "ivan@example.com", 1)
    active_seller(client, "petr@example.com", 2)

    async def two_passes() -> list[int]:
        now = datetime.now(UTC)
        return list(await asyncio.gather(award_places(now), award_places(now)))

    assert sorted(asyncio.run(two_passes())) == [0, 1]
    assert len(awarded_places()) == 1


# Другая стратегия подставляется без правки раздачи: место получает точка,
# которую назвала стратегия, хотя товаров у неё нет
class EveryApprovedPoint(AwardStrategy):
    async def find_candidates(
        self, session: AsyncSession, city_id: uuid.UUID
    ) -> list[PlaceCandidate]:
        rows = await session.execute(
            select(TradePoint.seller_id, TradePoint.id, TradePoint.inn)
            .where(TradePoint.city_id == city_id)
            .order_by(TradePoint.created_at)
        )
        return [
            PlaceCandidate(seller_id=seller_id, trade_point_id=point_id, inn=inn, category_ids=())
            for seller_id, point_id, inn in rows
        ]


def test_another_strategy_works_without_changes(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(
        AWARD_STRATEGIES, AwardStrategyKey.FIRST_ACTIVE_TRADE_POINTS, EveryApprovedPoint()
    )
    insert_run(insert_campaign(), {None: 5})
    approved_seller(client, "ivan@example.com", 1)

    assert run_award_pass() == 1
    assert [row["email"] for row in awarded_places()] == ["ivan@example.com"]


# Общее правило раздачи: одно место на аккаунт — даже если стратегия назвала
# его дважды
def test_one_place_per_account_whatever_the_strategy_says() -> None:
    seller_id = uuid.uuid4()
    line = SellerCampaignPlaces(id=uuid.uuid4(), category_id=None, places_count=5)
    candidates = [
        PlaceCandidate(seller_id=seller_id, trade_point_id=uuid.uuid4(), inn=fake_inn(1), category_ids=()),
        PlaceCandidate(seller_id=seller_id, trade_point_id=uuid.uuid4(), inn=fake_inn(2), category_ids=()),
    ]

    plan = plan_awards([line], {}, candidates, CampaignHolders(frozenset(), frozenset()))

    assert [planned.candidate.inn for planned in plan] == [fake_inn(1)]


# Письмо, значок у точки и место в «До каталога»
def test_seller_gets_letter_badge_and_place(
    client: TestClient, sent_letters: list[Letter]
) -> None:
    insert_run(insert_campaign(extra_benefits="Скидка на Pro навсегда"), {None: 5})
    trade_point_id = active_seller(client, "ivan@example.com", 1)
    run_award_pass()

    deliver_outbox_events()

    letter = next(letter for letter in sent_letters if "место" in letter.subject)
    assert letter.recipient == "ivan@example.com"
    assert letter.subject == "За вами закреплено место на Donseller"
    assert "акции «Среди первых» в Донецке" in letter.text
    assert "Pro бесплатно на 12 месяцев с дня открытия Donseller в Донецке" in letter.text
    assert "Скидка на Pro навсегда" in letter.text
    assert f"/account/points/{trade_point_id}" in letter.text

    page = client.get(f"/account/points/{trade_point_id}").text
    badge = next(
        button for button in parse_page(page).buttons if button.get("class") == "campaign-badge"
    )
    assert badge["title"] == BADGE_HINT
    assert "За вами закреплено место" in page


def test_awarded_pro_keeps_its_city_after_point_moves(client: TestClient) -> None:
    campaign_id = insert_campaign(pro_months=12)
    set_city_stage("recruiting", "Горловка")
    insert_run(campaign_id, {None: 2})
    insert_run(campaign_id, {None: 2}, city="Горловка")
    point_id = active_seller(client, "seller@example.com", 1)
    assert run_award_pass() == 1

    # Состояние после переезда и одобрения точки в новом городе.
    query(
        "UPDATE trade_points SET city_id = :city WHERE id = :point",
        city=uuid.UUID(city_id("Горловка")),
        point=uuid.UUID(point_id),
    )
    page = client.get(f"/account/points/{point_id}")

    assert page.status_code == 200
    assert "Pro бесплатно на 12 месяцев с дня открытия Donseller в Донецке" in page.text
    assert "с дня открытия Donseller в Горловке" not in page.text


# Заблокированному письмо не шлём, место остаётся
def test_blocked_seller_keeps_place_without_letter(
    client: TestClient, sent_letters: list[Letter]
) -> None:
    insert_run(insert_campaign(), {None: 5})
    active_seller(client, "ivan@example.com", 1)
    run_award_pass()
    query("UPDATE users SET status = 'blocked' WHERE email = 'ivan@example.com'")

    deliver_outbox_events()

    assert not [letter for letter in sent_letters if "место" in letter.subject]
    assert len(awarded_places()) == 1


# Продавец видит места своих направлений и «любое», а не чужие
def test_cabinet_shows_places_for_own_directions(client: TestClient) -> None:
    insert_run(insert_campaign(), {"Мебель": 3, "Сантехника": 2, None: 1})
    trade_point_id = approved_seller(client, "ivan@example.com", 1)

    page = client.get(f"/account/points/{trade_point_id}").text

    assert "Сантехника: свободно 2 из 2" in page
    assert "Любое направление: свободно 1 из 1" in page
    assert "Мебель: свободно" not in page
    assert "Pro бесплатно на 12 месяцев с дня открытия Donseller в Донецке" in page


# Каждая стратегия из списка выбора есть в коде раздачи, и у каждой есть
# название, пояснение и условие для людей. Новая стратегия без текстов
# уронит тест
def test_every_strategy_is_registered_and_named() -> None:
    names = templates.env.get_template("seller_campaigns/templates/campaign_names.html").module

    assert set(AWARD_STRATEGIES) == set(AwardStrategyKey)
    for key in AwardStrategyKey:
        assert str(names.award_strategy_name(key)).strip(), key
        assert str(names.award_strategy_hint(key)).strip(), key
        assert str(names.award_strategy_condition(key, 5, 5)).strip(), key
    for state in CampaignRunState:
        assert str(names.campaign_state_name(state)).strip(), state


# Акция только для чужих направлений: не «мест не осталось», а «для других»
def test_campaign_for_other_directions_is_explained(client: TestClient) -> None:
    insert_run(insert_campaign("Мебельный месяц"), {"Мебель": 3})
    trade_point_id = approved_seller(client, "ivan@example.com", 1)

    page = client.get(f"/account/points/{trade_point_id}").text

    assert "Места этой акции — для других направлений." in page
    assert "Мест для ваших направлений не осталось" not in page
    assert "Что даёт место" not in page


# Место на этот ИНН уже у другого аккаунта: продавец видит почему, а не
# «свободно» и условие, по которому место так и не придёт
def test_seller_sees_that_inn_already_holds_a_place(client: TestClient) -> None:
    insert_run(insert_campaign(), {None: 5})
    active_seller(client, "ivan@example.com", 1)
    run_award_pass()
    trade_point_id = active_seller(client, "petr@example.com", 1)
    assert run_award_pass() == 0

    page = client.get(f"/account/points/{trade_point_id}").text

    assert "Место в этой акции на ИНН вашей точки уже закреплено за другим аккаунтом" in page
    assert "свободно 4 из 5" not in page
    # У самого получившего — его место, а не эта строка
    sign_in_seller(client, "ivan@example.com")
    own_page = client.get("/account/points", follow_redirects=True).text
    assert "За вами закреплено место" in own_page
    assert "за другим аккаунтом" not in own_page
