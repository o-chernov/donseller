"""Переход с одобренными, ожидающими и старыми снимками. Без внешнего хранилища."""

import asyncio
import uuid

import pytest
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory
from conftest import add_product, new_photo_id, product_id_from, query, seller_with_approved_trade_point
from sqlalchemy.engine import Connection

from app.core.database import Base, worker_session


def _check_migration(connection: Connection, approved: str) -> None:
    sql = connection.exec_driver_sql
    sql("CREATE SCHEMA publication_test")
    sql("SET LOCAL search_path TO publication_test")
    # Снимок таблиц тестового каталога в отдельной схеме. Никаких изменений
    # в основной схеме, даже если проверка отката прервётся.
    for table in (
        "users", "photos", "products", "product_photos", "trade_points", "trade_point_photos",
        "storefront_banners", "photo_publications",
    ):
        sql(f"CREATE TABLE {table} (LIKE public.{table} INCLUDING ALL)")
        sql(f"INSERT INTO {table} SELECT * FROM public.{table}")
    migration = ScriptDirectory.from_config(Config("alembic.ini")).get_revision("3a4b8d71b064")
    context = MigrationContext.configure(connection, opts={"target_metadata": Base.metadata})
    with Operations.context(context):
        migration.module.downgrade()
        assert sql("SELECT to_regclass('photo_publications')").scalar_one() is None
        migration.module.upgrade()
        assert sql("SELECT photo_id, failures FROM photo_publications").all() == [(uuid.UUID(approved), 0)]
        with pytest.raises(RuntimeError, match="задания публикации"):
            migration.module.downgrade()
        sql("DELETE FROM photo_publications")
        sql("UPDATE photos SET withdrawn_at=now()")
        with pytest.raises(RuntimeError, match="изъятии"):
            migration.module.downgrade()
        sql("UPDATE photos SET withdrawn_at=NULL, file_source='deleting'")
        with pytest.raises(RuntimeError, match="изъятии"):
            migration.module.downgrade()
        sql("UPDATE photos SET file_source='published'")
        with pytest.raises(RuntimeError, match="опубликованных фото"):
            migration.module.downgrade()


def test_upgrade_only_schedules_already_approved_temporary_photos(client) -> None:
    point = seller_with_approved_trade_point(client)
    approved, pending = new_photo_id(), new_photo_id()
    product = product_id_from(add_product(client, point, photo_ids=[approved, new_photo_id()]))
    assert add_product(client, point, photo_ids=[pending]).status_code == 303
    query("UPDATE photos SET file_source='temporary' WHERE id IN (:a, :b)",
          a=uuid.UUID(approved), b=uuid.UUID(pending))
    query("UPDATE products SET moderation_status='approved' WHERE id=:id", id=uuid.UUID(product))

    async def check() -> None:
        async with worker_session() as session:
            connection = await session.connection()
            await connection.run_sync(_check_migration, approved)

    asyncio.run(check())


def _check_review_migration(connection: Connection) -> None:
    sql = connection.exec_driver_sql
    sql("CREATE SCHEMA photo_review_test")
    sql("SET LOCAL search_path TO photo_review_test")
    for table in ("photos", "product_assistance_jobs"):
        sql(f"CREATE TABLE {table} (id integer PRIMARY KEY)")
        sql(f"INSERT INTO {table} VALUES (1)")
    migration = ScriptDirectory.from_config(Config("alembic.ini")).get_revision("e6421a0b7e95")
    with Operations.context(MigrationContext.configure(connection)):
        migration.module.upgrade()
        assert sql("SELECT id, review_requested_at FROM photos").one() == (1, None)
        assert sql("SELECT id, photo_index FROM product_assistance_jobs").one() == (1, None)
        sql("UPDATE photos SET review_requested_at=now()")
        with pytest.raises(RuntimeError, match="открытые проверки"):
            migration.module.downgrade()
        sql("UPDATE photos SET review_requested_at=NULL")
        migration.module.downgrade()
        assert sql("SELECT * FROM photos").one() == (1,)
        assert sql("SELECT * FROM product_assistance_jobs").one() == (1,)


def test_downgrade_preserves_unresolved_reviews() -> None:
    async def check() -> None:
        async with worker_session() as session:
            connection = await session.connection()
            await connection.run_sync(_check_review_migration)

    asyncio.run(check())
