import asyncio
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from conftest import (
    MEDIA_DIR,
    add_product,
    confirm_email,
    create_trade_point,
    csrf_token_from,
    new_photo_id,
    own_photo_id,
    product_form,
    product_id_from,
    query,
    register,
    seller_with_approved_trade_point,
    signed_in_user_id,
)
from fastapi.testclient import TestClient
from photo_files import jpeg
from sqlalchemy import select, text
from sqlalchemy.dialects import postgresql

from app import worker
from app.core.database import Base, worker_session
from app.core.file_storage import FileStorage, FileStorageError
from app.modules.photos.domain.photo import Photo, find_own_photos
from app.modules.photos.domain.temporary_photo_file import TemporaryPhotoFile
from app.modules.photos.features.delete_unused_photos import service as cleanup

# Уборка фото: используемое не трогает, брошенное стирает через 14 дней,
# сбой хранилища ничего не портит

NOW = datetime(2026, 12, 7, 12, 0, tzinfo=UTC)
TWO_WEEKS = timedelta(days=14)
COPY_NAMES = ("small.webp", "medium.webp", "large.webp")


def _clean_up(now: datetime = NOW) -> int:
    return asyncio.run(cleanup.delete_unused_photos(worker.PHOTO_USAGES, now))


# Положить фото файлы: conftest создаёт только запись
def _with_files(photo_id: str) -> str:
    directory = MEDIA_DIR / "photos" / photo_id
    directory.mkdir(parents=True, exist_ok=True)
    for name in COPY_NAMES:
        (directory / name).write_bytes(b"webp")
    return photo_id


def _files(photo_id: str) -> set[str]:
    directory = MEDIA_DIR / "photos" / photo_id
    return {path.name for path in directory.glob("*")}


def _set_unused_since(photo_id: str, moment: datetime | None) -> None:
    query(
        "UPDATE photos SET unused_since = :moment WHERE id = :id",
        moment=moment,
        id=uuid.UUID(photo_id),
    )


def _unused_since() -> dict[str, datetime | None]:
    return {str(row["id"]): row["unused_since"] for row in query("SELECT id, unused_since FROM photos")}


# Список мест, где используются фото, полный: появится новая ссылка
# на photos, а в worker.py её не добавят — уборка сотрёт нужное. База
# не даст, но и лишнее не сотрётся
def test_every_reference_to_photos_is_known_to_cleanup() -> None:
    references = {
        column
        for table in Base.metadata.tables.values()
        for column in table.columns
        if any(key.references(Photo.__table__) for key in column.foreign_keys)
    }

    # Копии принадлежат самому фото. Считать их размещениями нельзя,
    # иначе ни одна брошенная загрузка не попадёт под уборку.
    references.remove(TemporaryPhotoFile.__table__.c.photo_id)
    assert references == {usage.property.columns[0] for usage in worker.PHOTO_USAGES}


def test_cleanup_removes_only_unused_temporary_copies(
    client: TestClient, monkeypatch: pytest.MonkeyPatch,
) -> None:
    point = seller_with_approved_trade_point(client)
    headers = {"X-CSRF-Token": csrf_token_from(client, "/account")}

    def upload() -> str:
        response = client.post(
            "/api/photos", files={"file": ("sample.jpg", jpeg(600, 600), "image/jpeg")}, headers=headers,
        )
        assert response.status_code == 201
        return response.json()["id"]

    pending, abandoned = upload(), upload()
    assert add_product(client, point, photo_ids=[pending]).status_code == 303
    # Открытый вопрос по файлу сам по себе не является размещением.
    query("UPDATE photos SET review_requested_at=now() WHERE id=:id", id=uuid.UUID(abandoned))
    _set_unused_since(pending, NOW - 2 * TWO_WEEKS)
    _set_unused_since(abandoned, NOW - timedelta(hours=23))
    monkeypatch.setattr(cleanup, "get_file_storage", lambda: pytest.fail("Удаление временных копий из БД"))
    assert _clean_up() == 0
    assert _clean_up(NOW + timedelta(hours=2)) == 1
    assert abandoned not in _unused_since()
    remaining = query("SELECT photo_id, size FROM temporary_photo_files")
    assert {str(row["photo_id"]) for row in remaining} == {pending}
    assert {row["size"] for row in remaining} == {"small", "medium", "large"}


def test_used_photos_are_kept_forever(client: TestClient) -> None:
    trade_point_id = seller_with_approved_trade_point(client)
    product_photo = _with_files(new_photo_id())
    add_product(client, trade_point_id, photo_ids=[product_photo])
    query(
        "UPDATE trade_points SET avatar_photo_id = :id", id=uuid.UUID(avatar := new_photo_id())
    )
    trade_point_photo = own_photo_id()
    for photo_id in (product_photo, trade_point_photo, avatar):
        _set_unused_since(photo_id, NOW - 10 * TWO_WEEKS)

    assert _clean_up() == 0

    # Отметка «не используется» снята: срок начнётся, когда фото уберут
    assert _unused_since() == {product_photo: None, trade_point_photo: None, avatar: None}
    assert _files(product_photo) == set(COPY_NAMES)


def test_abandoned_photo_is_deleted_after_two_weeks(client: TestClient) -> None:
    register(client)
    fresh = _with_files(new_photo_id())
    old = _with_files(new_photo_id())
    _set_unused_since(fresh, NOW - TWO_WEEKS + timedelta(minutes=1))
    _set_unused_since(old, NOW - TWO_WEEKS - timedelta(minutes=1))

    assert _clean_up() == 1

    assert set(_unused_since()) == {fresh}
    assert _files(fresh) == set(COPY_NAMES)
    assert _files(old) == set()


# Фото убрали с карточки: две недели начинаются с первой уборки после этого
def test_photo_removed_from_product_waits_two_weeks(client: TestClient) -> None:
    trade_point_id = seller_with_approved_trade_point(client)
    removed = _with_files(new_photo_id())
    product_id = product_id_from(
        add_product(client, trade_point_id, photo_ids=[own_photo_id(), removed])
    )
    _clean_up(NOW - timedelta(days=100))
    assert _unused_since()[removed] is None

    form = product_form()
    form["csrf_token"] = csrf_token_from(client, "/account/settings")
    client.post(f"/account/points/{trade_point_id}/products/{product_id}/edit", data=form)

    assert _clean_up() == 0
    assert _unused_since()[removed] == NOW
    assert _clean_up(NOW + TWO_WEEKS) == 0
    assert _clean_up(NOW + TWO_WEEKS + timedelta(hours=1)) == 1
    assert _files(removed) == set()


# Удалили аккаунт: точки и товары удаляет каскад в базе, событий о нём нет,
# а фото уборка найдёт сама
def test_photos_of_deleted_account_are_deleted(client: TestClient) -> None:
    trade_point_id = seller_with_approved_trade_point(client)
    photo_id = _with_files(new_photo_id())
    add_product(client, trade_point_id, photo_ids=[photo_id])
    _clean_up(NOW - timedelta(days=100))
    assert set(_unused_since().values()) == {None}

    query("DELETE FROM users")
    _clean_up()

    assert set(_unused_since().values()) == {NOW}
    assert query("SELECT DISTINCT uploaded_by FROM photos") == [{"uploaded_by": None}]
    assert _clean_up(NOW + 2 * TWO_WEEKS) == 2
    assert _files(photo_id) == set()


class BrokenStorage(FileStorage):
    def read(self, key: str, max_bytes: int) -> bytes:
        raise AssertionError("Чтение не ожидалось")

    def save(self, key: str, content: bytes, content_type: str) -> None:
        raise FileStorageError("хранилище не отвечает")

    def delete(self, key: str) -> None:
        raise FileStorageError("хранилище не отвечает")


def test_storage_failure_keeps_records_for_next_run(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    register(client)
    photo_ids = {_with_files(new_photo_id()) for _ in range(2)}
    for photo_id in photo_ids:
        _set_unused_since(photo_id, NOW - 2 * TWO_WEEKS)

    with monkeypatch.context() as broken:
        broken.setattr(cleanup, "get_file_storage", BrokenStorage)
        assert _clean_up() == 0
    assert set(_unused_since()) == photo_ids
    # Одна запись в логе, а не по одной на каждое фото
    assert caplog.text.count("Уборка фото остановлена") == 1

    assert _clean_up() == 2
    assert _unused_since() == {}


# Часть файлов уже стёрта, а запись осталась (сбой посередине): второй раз
# уборка доводит дело до конца
def test_missing_files_do_not_stop_cleanup(client: TestClient) -> None:
    register(client)
    photo_id = new_photo_id()
    _set_unused_since(photo_id, NOW - 2 * TWO_WEEKS)

    assert _clean_up() == 1
    assert _unused_since() == {}


# Фото прикрепили к товару уже после того, как уборка решила его стереть:
# удалить запись не даёт внешний ключ, файлы целы, остальные фото стираются
def test_photo_attached_at_last_moment_is_kept(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    trade_point_id = seller_with_approved_trade_point(client)
    attached = _with_files(new_photo_id())
    add_product(client, trade_point_id, photo_ids=[attached])
    abandoned = _with_files(new_photo_id())
    _set_unused_since(attached, NOW - 3 * TWO_WEEKS)
    _set_unused_since(abandoned, NOW - 2 * TWO_WEEKS)

    async def mark_nothing(*args: object) -> None:
        pass

    monkeypatch.setattr(cleanup, "_mark_usage", mark_nothing)

    assert _clean_up() == 1
    assert attached in _unused_since()
    assert _files(attached) == set(COPY_NAMES)
    assert _files(abandoned) == set()


# Форма как раз сохраняется: её транзакция держит строку фото, и уборка
# проходит мимо, а не ждёт
def test_photo_locked_by_form_is_skipped(client: TestClient) -> None:
    register(client)
    photo_id = _with_files(new_photo_id())
    seller_id = signed_in_user_id()
    _set_unused_since(photo_id, NOW - 2 * TWO_WEEKS)

    async def clean_up_during_save() -> int:
        async with worker_session() as form_session:
            assert len(await find_own_photos(form_session, seller_id, [uuid.UUID(photo_id)])) == 1
            async with asyncio.timeout(5):
                return await cleanup.delete_unused_photos(worker.PHOTO_USAGES, NOW)

    assert asyncio.run(clean_up_during_save()) == 0
    assert _files(photo_id) == set(COPY_NAMES)
    assert _clean_up() == 1


# Блокировка — именно FOR KEY SHARE: удалить строку нельзя, а отметку уборки
# обновить можно. Без read=True вышла бы более сильная
def test_form_takes_weakest_lock_that_prevents_deletion() -> None:
    statement = select(Photo.id).with_for_update(read=True, key_share=True)

    assert str(statement.compile(dialect=postgresql.dialect())).endswith("FOR KEY SHARE")


def test_one_run_deletes_limited_number(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    register(client)
    monkeypatch.setattr(cleanup, "DELETION_BATCH_SIZE", 2)
    oldest, older, old = (new_photo_id() for _ in range(3))
    for days, photo_id in ((60, oldest), (50, older), (40, old)):
        _set_unused_since(photo_id, NOW - timedelta(days=days))

    assert _clean_up() == 2
    # Первыми — те, что ждут дольше
    assert set(_unused_since()) == {old}
    assert _clean_up() == 1


def test_cleanup_runs_every_hour_and_expires() -> None:
    entry = worker.celery_app.conf.beat_schedule["delete-unused-photos"]

    assert entry["task"] == worker.clean_up_photos.name
    assert entry["schedule"].minute == {17}
    assert entry["schedule"].hour == set(range(24))
    # Запуски не копятся, пока воркер не работает
    assert entry["options"] == {"expires": 600, "expiration": 600}


# Задача целиком, с настоящим временем: свежее фото остаётся
def test_cleanup_task_runs(client: TestClient) -> None:
    register(client)
    confirm_email()
    create_trade_point(client)
    photo_id = new_photo_id()

    worker.clean_up_photos()

    assert photo_id in _unused_since()

    async def count() -> int:
        async with worker_session() as session:
            return await session.scalar(text("SELECT count(*) FROM photos"))

    assert asyncio.run(count()) == 2
