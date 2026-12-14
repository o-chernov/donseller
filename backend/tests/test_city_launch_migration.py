import asyncio
import uuid

from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory
from sqlalchemy import text
from sqlalchemy.engine import Connection

from app.core.database import worker_session


def _upgrade_with_homonymous_city(connection: Connection) -> None:
    # Отдельная схема в транзакции: проверяем настоящий переход со старой БД.
    # Закрытие тестовой сессии откатит и данные, и DDL.
    connection.exec_driver_sql("CREATE SCHEMA city_launch_test")
    connection.exec_driver_sql("SET LOCAL search_path TO city_launch_test")
    scripts = ScriptDirectory.from_config(Config("alembic.ini"))
    launch = scripts.get_revision("8cb1367e0d7a")
    other_city = uuid.uuid4()
    with Operations.context(MigrationContext.configure(connection)):
        for revision in reversed(list(scripts.walk_revisions("base", launch.down_revision))):
            revision.module.upgrade()
        connection.execute(
            text(
                "WITH region AS (INSERT INTO regions (id, name) VALUES (:region, 'Тестовый регион')"
                " RETURNING id) INSERT INTO cities (id, region_id, name)"
                " SELECT :city, id, 'Донецк' FROM region"
            ),
            {"region": uuid.uuid4(), "city": other_city},
        )
        launch.module.upgrade()

    addresses = dict(connection.exec_driver_sql(
        "SELECT id, slug FROM cities WHERE name = 'Донецк'"
    ).all())
    assert addresses.pop(other_city) == f"gorod-{other_city.hex}"
    assert list(addresses.values()) == ["donetsk"]


def test_city_launch_upgrades_homonymous_cities_in_different_regions() -> None:
    async def check() -> None:
        async with worker_session() as session:
            connection = await session.connection()
            await connection.run_sync(_upgrade_with_homonymous_city)

    asyncio.run(check())
