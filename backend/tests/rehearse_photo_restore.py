"""Явный прогон с локальными pg_dump и pg_restore. Рабочие данные не нужны."""

import asyncio
import os
import subprocess
import uuid
from contextlib import contextmanager

import asyncpg
from conftest import confirm_email, create_trade_point, query, register, trade_point_id_from
from direct_photos import direct_storage as direct_storage  # noqa: PLC0414 — фикстура pytest
from sqlalchemy.engine import make_url
from test_file_storage import cloud as cloud  # noqa: PLC0414 — фикстура pytest
from test_moderation import _admin_signs_in, _approve_trade_point
from test_photo_publication import _publish, _temporary
from test_photo_transition import _legacy_photo, _transfer

from app.core.settings import settings
from app.modules.catalog.features.prepare_photo_storage.service import TransferResult


@contextmanager
def _restored_database():
    """Восстановить снимок в отдельную пустую БД, удалить только созданную здесь копию."""
    source = make_url(settings.DATABASE_URL)
    if source.database != "donseller_test" or source.host not in ("127.0.0.1", "::1", "localhost") or source.query:
        raise RuntimeError("Репетиция разрешена только в локальной donseller_test")
    target = source.set(database="donseller_test_restore_" + uuid.uuid4().hex)
    env = {name: value for name, value in os.environ.items() if not name.startswith("PG")}
    env.update(PGHOST=source.host, PGPORT=str(source.port or 5432),
               PGUSER=source.username or "", PGPASSWORD=source.password or "")

    async def execute(statement: str) -> None:
        admin = source.set(database="postgres")
        connection = await asyncpg.connect(admin.render_as_string(hide_password=False))
        try:
            await connection.execute(statement)
        finally:
            await connection.close()

    backup = subprocess.run(
        ["pg_dump", "--no-password", "--format=custom", "--dbname", source.database],
        env=env, check=True, stdout=subprocess.PIPE, timeout=60,
    )
    asyncio.run(execute(f'CREATE DATABASE "{target.database}"'))
    try:
        subprocess.run(
            ["pg_restore", "--no-password", "--no-owner", "--no-acl", "--exit-on-error", "--dbname", target.database],
            env=env, check=True, input=backup.stdout, timeout=60,
        )
        yield target
    finally:
        asyncio.run(execute(f'DROP DATABASE "{target.database}"'))


def test_restore_in_flight_photo_and_replay_from_backup(client, direct_storage, monkeypatch) -> None:
    monkeypatch.setattr(settings, "PUBLIC_MEDIA_URL", None)
    register(client)
    confirm_email()
    approved, draft = _legacy_photo(), _legacy_photo()
    point = trade_point_id_from(create_trade_point(client, photo_ids=[approved]))
    _admin_signs_in(client)
    _approve_trade_point(client, point)
    assert _transfer(approved, "stage") == TransferResult.APPROVED
    assert _transfer(draft, "stage") == TransferResult.PRIVATE
    originals = direct_storage.objects.copy()
    assert len(originals) == 6

    with _restored_database() as restored:
        _publish(approved)
        assert _temporary(approved) == 0
        published = direct_storage.objects.copy()
        assert len(published) == 9
        # Вернуть парную копию бакета и переключить только сессии проверяемого воркера.
        direct_storage.objects = originals.copy()
        with monkeypatch.context() as recovered:
            recovered.setattr(settings, "DATABASE_URL", restored.render_as_string(hide_password=False))
            assert query("SELECT current_database() AS name")[0]["name"] == restored.database
            assert _temporary(approved) == _temporary(draft) == 3
            assert len(query("SELECT photo_id FROM photo_publications")) == 1
            _publish(approved)
            _publish(approved)
            assert direct_storage.objects == published
            assert _transfer(draft, "verify") == _transfer(approved, "verify") == TransferResult.VERIFIED
            assert _temporary(approved) == 0 and _temporary(draft) == 3
            assert not query("SELECT photo_id FROM photo_publications")
