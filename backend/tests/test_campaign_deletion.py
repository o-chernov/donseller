import pytest
from fastapi.testclient import TestClient

from campaign_steps import (
    CAMPAIGN_TITLE,
    active_seller,
    awarded_places,
    insert_campaign,
    insert_run,
    run_award_pass,
    set_activity_threshold,
    sign_in_admin,
    sign_in_seller,
)
from conftest import Letter, csrf_token_from, deliver_outbox_events, parse_page, query

# Удаление акции для продавцов: только после ввода её названия, вместе
# с выданными местами; получившим место — письмо с пояснением админа

CAMPAIGNS = "/account/cities/campaigns"
TABLES = ("seller_campaigns", "seller_campaign_runs", "seller_campaign_places", "seller_campaign_awards")


@pytest.fixture(autouse=True)
def one_product_is_enough() -> None:
    set_activity_threshold(1)


def _counts() -> dict[str, int]:
    return {
        table: query(f"SELECT count(*) AS count FROM {table}")[0]["count"] for table in TABLES
    }


def _delete(client: TestClient, campaign_id: str, **fields: str):
    data = {"csrf_token": csrf_token_from(client, "/account/settings"), **fields}
    return client.post(f"{CAMPAIGNS}/{campaign_id}/delete", data=data, follow_redirects=False)


# Кампания с двумя выданными местами в Донецке
def _campaign_with_two_places(client: TestClient) -> str:
    campaign_id = insert_campaign()
    insert_run(campaign_id, {None: 5})
    active_seller(client, "ivan@example.com", 1)
    active_seller(client, "petr@example.com", 2)
    assert run_award_pass() == 2
    return campaign_id


@pytest.mark.parametrize("typed", ["", "среди первых", "Среди первых!", "Другая"])
def test_deletion_requires_exact_title(client: TestClient, typed: str) -> None:
    campaign_id = _campaign_with_two_places(client)
    before = _counts()
    sign_in_admin(client)

    response = _delete(client, campaign_id, confirm_title=typed)

    assert response.status_code == 400
    assert "Название введено не так, как оно написано. Акция не удалена" in response.text
    assert _counts() == before


def test_delete_dialog_says_how_many_places_will_go(client: TestClient) -> None:
    campaign_id = _campaign_with_two_places(client)
    sign_in_admin(client)

    html = client.get(f"{CAMPAIGNS}/{campaign_id}").text

    assert "Пропадёт 2 выданных места" in html
    assert f"Введите название акции: <strong>{CAMPAIGN_TITLE}</strong>" in html


def test_deleting_campaign_removes_places_and_notifies_holders(
    client: TestClient, sent_letters: list[Letter]
) -> None:
    campaign_id = _campaign_with_two_places(client)
    deliver_outbox_events()
    sent_letters.clear()
    query("UPDATE users SET status = 'blocked' WHERE email = 'petr@example.com'")
    sign_in_admin(client)

    response = _delete(
        client, campaign_id, confirm_title=f"  {CAMPAIGN_TITLE} ", note="Акцию заменит новая"
    )

    assert response.headers["location"] == f"{CAMPAIGNS}?notice=campaign_deleted"
    assert _counts() == dict.fromkeys(TABLES, 0)

    deliver_outbox_events()
    cancelled = [letter for letter in sent_letters if letter.subject == "Акция на Donseller отменена"]
    assert [letter.recipient for letter in cancelled] == ["ivan@example.com"]
    letter = cancelled[0]
    assert CAMPAIGN_TITLE in letter.text
    assert "Акцию заменит новая" in letter.text

    # Ни акции на лендинге, ни значка у точки
    assert "Акция «Среди первых»" not in client.get("/donetsk").text
    sign_in_seller(client)
    page = client.get("/account/points", follow_redirects=True).text
    assert not [
        button for button in parse_page(page).buttons if button.get("class") == "campaign-badge"
    ]


# Двойное нажатие: акции уже нет — просто список акций
def test_repeated_deletion_goes_to_the_list(client: TestClient) -> None:
    campaign_id = insert_campaign()
    sign_in_admin(client)
    _delete(client, campaign_id, confirm_title=CAMPAIGN_TITLE)

    response = _delete(client, campaign_id, confirm_title=CAMPAIGN_TITLE)

    assert response.status_code == 303
    assert response.headers["location"] == CAMPAIGNS


def test_cancellation_note_is_limited(client: TestClient) -> None:
    campaign_id = _campaign_with_two_places(client)
    sign_in_admin(client)

    response = _delete(client, campaign_id, confirm_title=CAMPAIGN_TITLE, note="я" * 501)

    assert response.status_code == 400
    assert "Пояснение — не длиннее 500 символов" in response.text
    assert len(awarded_places()) == 2
