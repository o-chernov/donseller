"""Старая схема с реальным фото и защита единственных копий при откате."""

import asyncio

import pytest
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory
from sqlalchemy.engine import Connection

from app.core.database import Base, worker_session


def _check_migration(connection: Connection) -> None:
    sql = connection.exec_driver_sql
    sql("CREATE SCHEMA temporary_photo_test")
    sql("SET LOCAL search_path TO temporary_photo_test")
    scripts = ScriptDirectory.from_config(Config("alembic.ini"))
    migration = scripts.get_revision("7da3146d06d4")
    context = MigrationContext.configure(connection, opts={"target_metadata": Base.metadata})
    with Operations.context(context):
        for revision in reversed(list(scripts.walk_revisions("base", migration.down_revision))):
            revision.module.upgrade()
        old_id = sql(
            "INSERT INTO photos (id, width, height) VALUES (gen_random_uuid(), 800, 600) RETURNING id"
        ).scalar_one()
        migration.module.upgrade()
        assert sql("SELECT id, file_source FROM photos").all() == [(old_id, None)]
        assert not sql("SELECT photo_id FROM temporary_photo_files").all()

        sql("INSERT INTO photos (id, width, height, file_source) "
            "VALUES (gen_random_uuid(), 640, 480, 'temporary')")
        sql("INSERT INTO temporary_photo_files (photo_id, size, content) "
            "SELECT id, 'medium', 'webp' FROM photos WHERE file_source='temporary'")
        with pytest.raises(RuntimeError, match="временные фотографии"):
            migration.module.downgrade()
        assert sql("SELECT content FROM temporary_photo_files").scalar_one() == b"webp"

        sql("DELETE FROM photos WHERE file_source='temporary'")
        assert not sql("SELECT photo_id FROM temporary_photo_files").all()
        migration.module.downgrade()
        assert sql("SELECT to_regclass('temporary_photo_files')").scalar_one() is None
        assert sql("SELECT id, width, height FROM photos").all() == [(old_id, 800, 600)]
        migration.module.upgrade()
        assert sql("SELECT id, file_source FROM photos").all() == [(old_id, None)]


def test_temporary_photo_migration_preserves_old_rows_and_refuses_data_loss() -> None:
    async def check() -> None:
        async with worker_session() as session:
            connection = await session.connection()
            await connection.run_sync(_check_migration)

    asyncio.run(check())
