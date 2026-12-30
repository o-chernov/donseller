"""Начальные условия действительно создаёт миграция, независимо от фикстур тестов."""

import asyncio

from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory
from sqlalchemy.engine import Connection

from app.core.database import Base, worker_session


def _check_settings(connection: Connection) -> None:
    connection.exec_driver_sql("CREATE SCHEMA assistance_test")
    connection.exec_driver_sql("SET LOCAL search_path TO assistance_test")
    scripts = ScriptDirectory.from_config(Config("alembic.ini"))
    migration = scripts.get_revision("2b9c9b443a72")
    with Operations.context(MigrationContext.configure(connection)):
        for revision in reversed(list(scripts.walk_revisions("base", migration.down_revision))):
            revision.module.upgrade()
        migration.module.upgrade()
        assert connection.exec_driver_sql(
            "SELECT id, version, enabled, fills, descriptions, transcriptions, model, quality, "
            "style, target_length, additional_instruction FROM product_assistance_settings"
        ).all() == [(1, 1, False, 0, 0, 0, "primary", "standard", "neutral", 180, "")]
        assert connection.exec_driver_sql(
            "SELECT tariff, photo_allowed, max_photos, voice_allowed, max_photos_with_voice, "
            "daily_fill_limit FROM product_assistance_policies ORDER BY tariff"
        ).all() == [("free", True, 1, False, 1, 0), ("pro", True, 5, True, 2, 0)]
        migration.module.downgrade()
        assert connection.exec_driver_sql(
            "SELECT table_name FROM information_schema.tables WHERE table_schema='assistance_test' "
            "AND table_name LIKE 'product_assistance_%'"
        ).all() == []
        assert connection.exec_driver_sql("SELECT to_regclass('users')").scalar_one() == "users"


def test_settings_migration_upgrade_and_downgrade() -> None:
    async def check() -> None:
        async with worker_session() as session:
            connection = await session.connection()
            await connection.run_sync(_check_settings)

    asyncio.run(check())


def _check_voice(connection: Connection, scripts: ScriptDirectory) -> None:
    """Рядом со старым заданием по фото начато распознавание. Откат разделяет их расходы."""
    voice = scripts.get_revision("54fda3c9b297")
    voice.module.upgrade()
    assert connection.exec_driver_sql(
        "SELECT with_voice, transcription_started, transcription_completed FROM product_assistance_jobs"
    ).all() == [(False, False, False)]
    connection.exec_driver_sql("""
        INSERT INTO product_assistance_jobs
        (id, seller_id, request_key, input_fingerprint, state, created_at, expires_at,
         attempt_id, description_started, settings_version, model, quality, style,
         target_length, additional_instruction, with_voice, transcription_started)
        SELECT gen_random_uuid(), id, gen_random_uuid(), 'voice', 'running',
            now(), now() + interval '1 minute', gen_random_uuid(), false,
            1, 'primary', 'standard', 'neutral', 180, '', true, true FROM users
    """)
    connection.exec_driver_sql(
        "INSERT INTO product_assistance_job_recordings "
        "SELECT id, decode(repeat('00', 46), 'hex'), 1 FROM product_assistance_jobs WHERE with_voice"
    )
    connection.exec_driver_sql(
        "UPDATE product_assistance_project_usage SET fills_reserved=2, descriptions_reserved=2, "
        "transcriptions_reserved=1"
    )
    connection.exec_driver_sql("UPDATE product_assistance_seller_usage SET reserved=2")
    limits = scripts.get_revision("fe25a0611bd4")
    limits.module.upgrade()
    assert connection.exec_driver_sql(
        "SELECT count(*) FROM pg_constraint WHERE contype='c' "
        "AND conrelid='product_assistance_job_recordings'::regclass"
    ).scalar_one() == 0
    connection.exec_driver_sql(
        "UPDATE product_assistance_jobs SET with_voice=NULL, transcription_started=NULL, "
        "transcription_completed=NULL WHERE NOT with_voice"
    )
    routes = scripts.get_revision("2c78f6af18c9")
    routes.module.upgrade()
    assert connection.exec_driver_sql(
        "SELECT provider, model, fallback_model, failure_threshold, failure_window_seconds, pause_seconds "
        "FROM product_assistance_settings"
    ).all() == [("deepseek", "primary", None, 2, 60, 60)]
    assert connection.exec_driver_sql(
        "SELECT provider, profile_version, speech_route FROM product_assistance_jobs ORDER BY speech_route"
    ).all() == [("deepseek", 1, "deepseek_asr"), ("deepseek", 1, "none")]
    connection.exec_driver_sql(
        "UPDATE product_assistance_settings SET model='yandex_glm', provider='yandex_ai_studio', enabled=true"
    )
    routes.module.downgrade()
    assert connection.exec_driver_sql(
        "SELECT enabled, model FROM product_assistance_settings"
    ).all() == [(False, "primary")]
    assert connection.exec_driver_sql("SELECT to_regclass('product_assistance_health')").scalar_one() is None
    limits.module.downgrade()
    assert connection.exec_driver_sql(
        "SELECT count(*) FROM pg_constraint WHERE contype='c' "
        "AND conrelid='product_assistance_job_recordings'::regclass"
    ).scalar_one() == 2
    assert connection.exec_driver_sql(
        "SELECT with_voice, transcription_started FROM product_assistance_jobs ORDER BY with_voice"
    ).all() == [(False, False), (True, True)]
    assert connection.exec_driver_sql(
        "SELECT octet_length(content) FROM product_assistance_job_recordings"
    ).scalar_one() == 46
    voice.module.downgrade()
    assert connection.exec_driver_sql(
        "SELECT to_regclass('product_assistance_job_recordings')"
    ).scalar_one() is None
    assert connection.exec_driver_sql(
        "SELECT state, description_started FROM product_assistance_jobs ORDER BY state"
    ).all() == [("failed", False), ("running", True)]
    assert connection.exec_driver_sql(
        "SELECT fills_reserved, descriptions_used, descriptions_reserved, "
        "transcriptions_used, transcriptions_reserved FROM product_assistance_project_usage"
    ).all() == [(1, 3, 1, 1, 0)]
    assert connection.exec_driver_sql("SELECT reserved FROM product_assistance_seller_usage").scalar_one() == 1


def _check_jobs(connection: Connection) -> None:
    """Откат при незавершённом вызове сохраняет только возможную оплату."""
    connection.exec_driver_sql("CREATE SCHEMA assistance_jobs_test")
    connection.exec_driver_sql("SET LOCAL search_path TO assistance_jobs_test")
    scripts = ScriptDirectory.from_config(Config("alembic.ini"))
    migration = scripts.get_revision("d3c92af5018b")
    context = MigrationContext.configure(connection, opts={"target_metadata": Base.metadata})
    with Operations.context(context):
        for revision in reversed(list(scripts.walk_revisions("base", migration.down_revision))):
            revision.module.upgrade()
        migration.module.upgrade()
        connection.exec_driver_sql(
            "INSERT INTO users (id, email, password_hash, role, status, created_at, updated_at) "
            "VALUES (gen_random_uuid(), 'photo@example.com', 'not-a-hash', 'seller', 'active', now(), now())"
        )
        connection.exec_driver_sql(
            "INSERT INTO product_assistance_project_usage VALUES "
            "(now() - interval '1 hour', 2, 1, 3, 1, 0, 0)"
        )
        connection.exec_driver_sql(
            "INSERT INTO product_assistance_seller_usage "
            "SELECT id, now() - interval '1 hour', 2, 1 FROM users"
        )
        connection.exec_driver_sql("""
            INSERT INTO product_assistance_jobs
            (id, seller_id, request_key, input_fingerprint, state, created_at, expires_at,
             attempt_id, description_started, settings_version, model, quality, style,
             target_length, additional_instruction)
            SELECT gen_random_uuid(), id, gen_random_uuid(), 'fingerprint', 'running',
                now(), now() + interval '1 minute', gen_random_uuid(), true,
                1, 'primary', 'standard', 'neutral', 180, '' FROM users
        """)
        _check_voice(connection, scripts)
        migration.module.downgrade()
        assert connection.exec_driver_sql(
            "SELECT fills_used, fills_reserved, descriptions_used, descriptions_reserved "
            "FROM product_assistance_project_usage"
        ).all() == [(2, 0, 4, 0)]
        assert connection.exec_driver_sql(
            "SELECT used, reserved FROM product_assistance_seller_usage"
        ).all() == [(2, 0)]
        migration.module.upgrade()
        assert connection.exec_driver_sql("SELECT count(*) FROM product_assistance_jobs").scalar_one() == 0


def test_jobs_migration_releases_reservations_before_downgrade() -> None:
    async def check() -> None:
        async with worker_session() as session:
            connection = await session.connection()
            await connection.run_sync(_check_jobs)

    asyncio.run(check())
