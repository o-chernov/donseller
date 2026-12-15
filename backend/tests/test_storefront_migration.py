import asyncio

from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory
from sqlalchemy import text
from sqlalchemy.engine import Connection

from app.core.database import worker_session


def _check_old_trade_point(connection: Connection) -> None:
    # Как в test_city_launch_migration, DDL и записи живут до отката транзакции.
    connection.exec_driver_sql("CREATE SCHEMA storefront_test")
    connection.exec_driver_sql("SET LOCAL search_path TO storefront_test")
    scripts = ScriptDirectory.from_config(Config("alembic.ini"))
    storefront = scripts.get_revision("a81432dc9f71")
    insert_point = """
        INSERT INTO trade_points (id, seller_id, name, slug, goods_condition, kind,
            city_id, opening_hours, payment_methods, moderation_status, moderation_requested_at)
        SELECT gen_random_uuid(), users.id, 'Магазин', :slug, 'new', 'store', cities.id,
            '{}', '[]', 'approved', now()
        FROM users CROSS JOIN cities LIMIT 1
    """
    with Operations.context(MigrationContext.configure(connection)):
        for revision in reversed(list(scripts.walk_revisions("base", storefront.down_revision))):
            revision.module.upgrade()
        connection.exec_driver_sql(
            "INSERT INTO users (id, email, password_hash, role, status, created_at, updated_at) "
            "VALUES (gen_random_uuid(), 'store@example.com', 'not-a-hash', 'seller', 'active', now(), now())"
        )
        connection.execute(text(insert_point), {"slug": "before"})
        storefront.module.upgrade()
        # При откате приложения прежний INSERT без настройки обложки по-прежнему допустим.
        connection.execute(text(insert_point), {"slug": "after"})
        assert connection.exec_driver_sql(
            "SELECT slug, cover_enabled FROM trade_points ORDER BY slug"
        ).all() == [("after", None), ("before", None)]
        storefront.module.downgrade()
        assert connection.exec_driver_sql("SELECT count(*) FROM trade_points").scalar_one() == 2


def test_storefront_migration_keeps_points_and_accepts_old_insert() -> None:
    async def check() -> None:
        async with worker_session() as session:
            connection = await session.connection()
            await connection.run_sync(_check_old_trade_point)

    asyncio.run(check())
