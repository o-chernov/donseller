"""Лимит фактических байтов и разделение доступа к материалам продавцов."""

import asyncio
from datetime import UTC, datetime

import pytest
from conftest import (
    add_product,
    csrf_token_from,
    query,
    register,
    seller_with_approved_trade_point,
    sign_in_as,
    signed_in_user_id,
    wait_until_blocked,
)
from fastapi.testclient import TestClient
from photo_files import jpeg
from sqlalchemy import event

from app.core.database import engine, worker_session
from app.core.file_storage import FileStorageError
from app.core.images import ImageCopy
from app.modules.photos.domain.errors import PhotosTemporarilyUnavailable
from app.modules.photos.domain.photo import PhotoSize
from app.modules.photos.domain.photo_copy import find_photo_copies
from app.modules.photos.domain.photo_intake import PreparedPhoto, add_photo


@pytest.mark.parametrize("commit_first", [True, False])
def test_two_uploads_compete_for_last_bytes(client: TestClient, commit_first: bool) -> None:
    register(client)
    seller = signed_in_user_id()
    now = datetime.now(UTC)
    prepared = PreparedPhoto({size: ImageCopy(600, 600, b"copy") for size in PhotoSize})
    limit = sum(len(copy.content) for copy in prepared.copies.values())

    async def race() -> None:
        async with asyncio.timeout(10), worker_session() as first, worker_session() as second:
            await add_photo(first, seller, prepared, now, temporary_limit=limit)
            task = asyncio.create_task(add_photo(second, seller, prepared, now, temporary_limit=limit))
            await wait_until_blocked(first, task)
            if commit_first:
                await first.commit()
                with pytest.raises(PhotosTemporarilyUnavailable):
                    await task
                await second.rollback()
            else:
                await first.rollback()
                await task
                await second.commit()

    asyncio.run(race())
    assert len(query("SELECT id FROM photos")) == 1
    assert len(query("SELECT size FROM temporary_photo_files")) == len(PhotoSize)


def test_copy_too_large_for_worker_is_not_returned(client: TestClient) -> None:
    register(client)
    seller = signed_in_user_id()
    prepared = PreparedPhoto({size: ImageCopy(600, 600, b"private-image") for size in PhotoSize})

    async def check() -> None:
        async with worker_session() as session:
            photo = await add_photo(session, seller, prepared, datetime.now(UTC), temporary_limit=100)
            await session.commit()
            unavailable, = await find_photo_copies(session, [photo.id], PhotoSize.MEDIUM, 5)
            available, = await find_photo_copies(session, [photo.id], PhotoSize.MEDIUM, 100)
            await session.commit()
        assert unavailable.content is None
        with pytest.raises(FileStorageError):
            unavailable.read(lambda *_: pytest.fail("Обращение к другому источнику"), 5)
        assert available.content == b"private-image"
        assert "private-image" not in repr(available)

    asyncio.run(check())


def test_invalid_form_keeps_private_photo_without_loading_its_bytes(client: TestClient) -> None:
    point = seller_with_approved_trade_point(client)
    result = client.post(
        "/api/photos", files={"file": ("draft.jpg", jpeg(600, 600), "image/jpeg")},
        headers={"X-CSRF-Token": csrf_token_from(client, "/account")},
    )
    assert result.status_code == 201
    photo = result.json()
    queries = []

    def observe(connection, cursor, statement, parameters, context, executemany):
        if "temporary_photo_files" in statement:
            queries.append(statement)

    event.listen(engine.sync_engine, "before_cursor_execute", observe)
    try:
        invalid = add_product(client, point, price="?", photo_ids=[photo["id"]])
        assert invalid.status_code == 400 and photo["id"] in invalid.text
        assert not query("SELECT id FROM products")
        assert not queries
        assert client.get(photo["small_url"]).status_code == 200
        assert len(queries) == 1
        queries.clear()
        assert add_product(client, point, photo_ids=[photo["id"]]).status_code == 303
        client.cookies.clear()
        sign_in_as(client, "seller", "other@example.com")
        for size in PhotoSize:
            assert client.get(photo[f"{size}_url"]).status_code == 404
            assert client.head(f"/media/public/photos/{photo['id']}/{size}.webp").status_code == 404
        assert not queries
    finally:
        event.remove(engine.sync_engine, "before_cursor_execute", observe)
