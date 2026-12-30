"""Включение и откат пилота в отдельной схеме только тестовой базы."""

import asyncio

import pytest
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory
from sqlalchemy.engine import Connection

from app.core.database import worker_session


def _check(connection: Connection) -> None:
    sql = connection.exec_driver_sql
    sql("CREATE SCHEMA opinion_test")
    sql("SET LOCAL search_path TO opinion_test")
    migration = ScriptDirectory.from_config(Config("alembic.ini")).get_revision("8c943e52d1af").module
    with Operations.context(MigrationContext.configure(connection)):
        migration.upgrade()
        assert sql("SELECT enabled, daily_limit, model FROM product_opinion_settings").one() == (False, 0, "yandex_flash")
        migration.downgrade()
        assert sql("SELECT to_regclass('product_opinions')").scalar_one() is None
        migration.upgrade()
        sql(
            "INSERT INTO product_opinions (id, product_id, submitted_at, photo_order, rules_version, "
            "settings_version, model, profile_version, state, expires_at) "
            "VALUES (gen_random_uuid(), gen_random_uuid(), now(), '', 1, 2, 'yandex_glm', 1, 'pending', now())"
        )
        with pytest.raises(RuntimeError, match="задания и расход"):
            migration.downgrade()
        assert sql("SELECT count(*) FROM product_opinions").scalar_one() == 1


def test_settings_are_off_and_rollback_protects_jobs() -> None:
    async def check() -> None:
        async with worker_session() as session:
            connection = await session.connection()
            await connection.run_sync(_check)

    asyncio.run(check())
