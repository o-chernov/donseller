import asyncio
import uuid
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import worker_session
from app.core.errors import ValidationFailed
from app.modules.management_app.features.cities.service import connect_campaign
from app.modules.seller_campaigns.domain.campaign_deletion import delete_campaign
from app.modules.seller_campaigns.domain.campaign_run import SellerCampaignRun
from app.modules.seller_campaigns.domain.errors import CampaignNotFound, PlacesBelowTaken
from campaign_steps import (
    CAMPAIGN_TITLE,
    active_seller,
    insert_campaign,
    insert_run,
    set_activity_threshold,
)
from conftest import category_id, city_id, query

# Действия с одной акцией в одно и то же время: раздача мест, удаление,
# подключение к городу. Порядок блокировок у всех один — акция в городе,
# потом сама акция, — иначе два действия ждали бы друг друга (deadlock).
# Второе действие в тесте начинается, пока первое держит блокировки:
# пауза даёт ему дойти до своей блокировки

# Сколько ждать, чтобы второе действие точно дошло до блокировки
LOCK_WAIT_SECONDS = 0.5


# Раздача мест держит акцию в городе, как award_places
async def _lock_run_like_award_pass(session: AsyncSession, run_id: str) -> None:
    await session.execute(
        select(SellerCampaignRun.id)
        .where(SellerCampaignRun.id == uuid.UUID(run_id))
        .with_for_update(key_share=True)
    )


# Раздача записывает место: внешний ключ берёт и строку акции
async def _insert_award(session: AsyncSession, campaign_id: str, holder: dict) -> None:
    await session.execute(
        text(
            "INSERT INTO seller_campaign_awards (id, campaign_id, places_id, seller_id, inn,"
            " trade_point_id, pro_months, awarded_at) VALUES (:id, :campaign_id, :places_id,"
            " :seller_id, :inn, :trade_point_id, 12, :now)"
        ),
        {"id": uuid.uuid4(), "campaign_id": uuid.UUID(campaign_id), "now": datetime.now(UTC), **holder},
    )


def _holder() -> dict:
    row = query(
        "SELECT tp.seller_id, tp.id AS trade_point_id, tp.inn, p.id AS places_id"
        " FROM trade_points tp, seller_campaign_places p"
    )[0]
    return dict(row)


def _count(table: str) -> int:
    return query(f"SELECT count(*) AS count FROM {table}")[0]["count"]


@pytest.fixture(autouse=True)
def one_product_is_enough() -> None:
    set_activity_threshold(1)


# Удаляют акцию, пока раздача держит акцию в городе и пишет место: удаление
# дожидается раздачи и стирает и это место
def test_deletion_waits_for_award_pass(client: TestClient) -> None:
    campaign_id = insert_campaign()
    run_id = insert_run(campaign_id, {None: 5})
    active_seller(client, "ivan@example.com", 1)
    holder = _holder()

    async def scenario() -> None:
        async with worker_session() as award_session, worker_session() as delete_session:
            await _lock_run_like_award_pass(award_session, run_id)

            async def delete() -> None:
                await delete_campaign(delete_session, uuid.UUID(campaign_id), CAMPAIGN_TITLE, "")
                await delete_session.commit()

            deletion = asyncio.create_task(delete())
            await asyncio.sleep(LOCK_WAIT_SECONDS)
            await _insert_award(award_session, campaign_id, holder)
            await award_session.commit()
            await deletion

    asyncio.run(scenario())

    assert _count("seller_campaigns") == 0
    assert _count("seller_campaign_awards") == 0
    # Получившему место в последний момент тоже уйдёт письмо об отмене
    assert query("SELECT count(*) AS count FROM outbox_events WHERE name = 'seller_campaigns.campaign_cancelled'")[0]["count"] == 1


# Подключают акцию к городу, пока её удаляют: понятная ошибка «акции нет»,
# а не нарушение внешнего ключа
def test_connect_during_deletion_says_campaign_is_gone(client: TestClient) -> None:
    campaign_id = insert_campaign()
    insert_run(campaign_id, {None: 5})
    gorlovka = uuid.UUID(city_id("Горловка"))

    async def scenario() -> None:
        async with worker_session() as delete_session, worker_session() as connect_session:
            await delete_campaign(delete_session, uuid.UUID(campaign_id), CAMPAIGN_TITLE, "")
            connecting = asyncio.create_task(
                connect_campaign(connect_session, gorlovka, uuid.UUID(campaign_id), {None: "5"})
            )
            await asyncio.sleep(LOCK_WAIT_SECONDS)
            await delete_session.commit()
            with pytest.raises(CampaignNotFound):
                await connecting

    asyncio.run(scenario())

    assert _count("seller_campaign_runs") == 0


# Форма подключения со старой страницы, пока раздача выдаёт место: занятое
# считается после раздачи, и выданное место не теряет свою строку
def test_stale_connect_waits_for_award_pass(client: TestClient) -> None:
    campaign_id = insert_campaign()
    run_id = insert_run(campaign_id, {None: 5})
    active_seller(client, "ivan@example.com", 1)
    holder = _holder()
    donetsk = uuid.UUID(city_id())
    furniture = uuid.UUID(category_id("Мебель"))

    async def scenario() -> None:
        async with worker_session() as award_session, worker_session() as connect_session:
            await _lock_run_like_award_pass(award_session, run_id)
            await _insert_award(award_session, campaign_id, holder)
            # Старая форма: «любое направление» убрали, оставили 3 места в «Мебели»
            connecting = asyncio.create_task(
                connect_campaign(
                    connect_session, donetsk, uuid.UUID(campaign_id), {None: "", furniture: "3"}
                )
            )
            await asyncio.sleep(LOCK_WAIT_SECONDS)
            await award_session.commit()
            with pytest.raises(ValidationFailed) as failure:
                await connecting
            assert [type(error) for error in failure.value.errors] == [PlacesBelowTaken]

    asyncio.run(scenario())

    assert _count("seller_campaign_awards") == 1
    assert query("SELECT places_count FROM seller_campaign_places")[0]["places_count"] == 5
