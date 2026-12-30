"""Одобрение и доставка независимы. Внешнее хранилище в этих тестах локальное."""

import asyncio
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from campaign_steps import set_activity_threshold
from conftest import (
    MEDIA_DIR,
    add_product,
    confirm_email,
    create_trade_point,
    csrf_token_from,
    product_id_from,
    query,
    register,
    seller_with_approved_trade_point,
    trade_point_id_from,
    trade_point_slug,
)
from fastapi.testclient import TestClient
from photo_files import jpeg
from test_active_trade_points import _active
from test_file_storage import cloud as cloud  # noqa: PLC0414 — pytest ищет фикстуру по имени аргумента
from test_moderation import (
    _admin_signs_in,
    _approve_product,
    _approve_trade_point,
    _edit_product,
    _reject_product,
    _requested_at,
    _seller_signs_in,
    _status,
)
from test_photo_cleanup import COPY_NAMES, NOW, TWO_WEEKS, _clean_up, _set_unused_since
from test_public_storefront import _add, _post

from app import worker
from app.core.file_storage import FileStorageError, get_file_storage
from app.core.local_time import DISPLAY_TIMEZONE
from app.core.s3_file_storage import S3FileStorage
from app.modules.catalog.domain import photo_publication
from app.modules.catalog.features.publish_photo import service
from app.modules.catalog.features.publish_photo.service import publish_photo

WITHDRAW = "/account/moderation/photos/withdraw"


def _files(photo: str) -> set[str]:
    directory = MEDIA_DIR / "published" / "photos" / photo
    return {path.name for path in directory.glob("*")}


def _upload(client: TestClient) -> str:
    response = client.post(
        "/api/photos", files={"file": ("sample.jpg", jpeg(600, 600), "image/jpeg")},
        headers={"X-CSRF-Token": csrf_token_from(client, "/account")},
    )
    assert response.status_code == 201
    return response.json()["id"]


def _approved(client: TestClient) -> tuple[str, str, str]:
    point = seller_with_approved_trade_point(client)
    photo = _upload(client)
    product = product_id_from(add_product(client, point, photo_ids=[photo]))
    assert not _files(photo)
    assert not query("SELECT photo_id FROM photo_publications")
    _admin_signs_in(client)
    assert _approve_product(client, product).status_code == 303
    return point, product, photo


def _publish(photo: str) -> None:
    asyncio.run(publish_photo(uuid.UUID(photo)))


def _temporary(photo: str) -> int:
    return len(query("SELECT size FROM temporary_photo_files WHERE photo_id=:id", id=uuid.UUID(photo)))


def _expire_lease() -> None:
    query("UPDATE photo_publications SET next_attempt_at=now()-interval '1 second'")


def _check_removal_later(photo: str, delay: timedelta) -> None:
    """Перенести время остановки и назначенной сверки вместе, без реального ожидания."""
    photo_id = uuid.UUID(photo)
    assert asyncio.run(service.due_publications(datetime.now(UTC))) == []
    assert asyncio.run(service.due_publications(datetime.now(UTC) + delay)) == [photo_id]
    query(
        "UPDATE photos SET withdrawn_at=withdrawn_at-CAST(:delay AS interval), "
        "review_requested_at=review_requested_at-CAST(:delay AS interval) WHERE id=:id",
        delay=delay, id=photo_id,
    )
    query("UPDATE photo_publications SET next_attempt_at=next_attempt_at-CAST(:delay AS interval)", delay=delay)
    assert asyncio.run(service.due_publications(datetime.now(UTC))) == [photo_id]
    _publish(photo)


def _withdraw(client: TestClient, photo: str):
    return client.post(
        WITHDRAW, data={"photo_id": photo, "csrf_token": csrf_token_from(client, "/account")},
        follow_redirects=False,
    )


def test_review_during_delivery_removes_partial_copies_and_allows_withdrawal(
    client: TestClient, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, product, photo = _approved(client)
    storage = get_file_storage()
    save = storage.save
    writes = []

    def signal_after_put(key, content, content_type):
        save(key, content, content_type)
        writes.append(key)
        query("UPDATE photos SET review_requested_at=now() WHERE id=:id", id=uuid.UUID(photo))

    monkeypatch.setattr(storage, "save", signal_after_put)
    _publish(photo)
    assert len(writes) == 1 and not _files(photo)
    assert _temporary(photo) == 3 and query("SELECT photo_id FROM photo_publications")
    assert _status("products", product) == "approved"
    assert "Проверить фото после одобрения" in client.get("/account/moderation").text
    assert _withdraw(client, photo).status_code == 303
    _publish(photo)
    assert _temporary(photo) == 0 and not _files(photo)
    assert not query("SELECT id FROM photos WHERE review_requested_at IS NOT NULL")


def test_late_write_during_review_is_removed_and_dismissal_resumes_delivery(client, monkeypatch) -> None:
    _, _, photo = _approved(client)
    storage = get_file_storage()
    sent = []

    def timeout(*args):
        sent.append(args)
        query("UPDATE photos SET review_requested_at=now() WHERE id=:id", id=uuid.UUID(photo))
        raise FileStorageError("Потерян ответ PUT")

    with monkeypatch.context() as late:
        late.setattr(storage, "save", timeout)
        _publish(photo)
    assert len(sent) == 1 and not _files(photo)
    storage.save(*sent[0])
    assert len(_files(photo)) == 1
    _check_removal_later(photo, service.LEASE + timedelta(seconds=2))
    assert not _files(photo) and _temporary(photo) == 3
    mark, = query("SELECT review_requested_at FROM photos WHERE id=:id", id=uuid.UUID(photo))
    response = client.post(
        f"/account/moderation/photos/{photo}/dismiss-risk", follow_redirects=False,
        data={"requested_at": mark["review_requested_at"].isoformat(), "csrf_token": csrf_token_from(client, "/account")},
    )
    assert response.status_code == 303
    assert asyncio.run(service.due_publications(datetime.now(UTC))) == [uuid.UUID(photo)]
    _publish(photo)
    assert _files(photo) == set(COPY_NAMES) and _temporary(photo) == 0
    assert not query("SELECT photo_id FROM photo_publications")


@pytest.mark.parametrize("fail_after", [1, 2, 3])
def test_lost_reply_keeps_all_temporary_sizes_and_retries_only_missing(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, fail_after: int,
) -> None:
    point, product, photo = _approved(client)
    page = f"/{trade_point_slug(point)}/products/{product}"
    assert client.get(page).status_code == 404
    assert _status("products", product) == "approved"
    assert not _files(photo)
    storage = get_file_storage()
    save = storage.save
    writes = []

    def lost_reply(key, content, content_type):
        assert not query("SELECT pid FROM pg_stat_activity WHERE datname=current_database() "
                         "AND pid<>pg_backend_pid() AND state LIKE 'idle in transaction%'")
        save(key, content, content_type)
        writes.append(key)
        if len(writes) == fail_after:
            _publish(photo)  # Повторный запуск во время захвата.
            raise FileStorageError("Потерян ответ")

    monkeypatch.setattr(storage, "save", lost_reply)
    _publish(photo)
    _publish(photo)  # Срок повтора ещё не наступил.
    assert len(writes) == fail_after
    assert _temporary(photo) == 3
    assert client.get(page).status_code == 404
    assert query("SELECT failures FROM photo_publications")[0]["failures"] == 1
    assert "Задержаны публикация или удаление" in client.get("/account/moderation").text
    _seller_signs_in(client)
    account = f"/account/points/{point}"
    html = client.get(account).text
    assert "Одобрено, публикуем фотографии" in html and "Повторить сейчас" in html
    retry = account + "/photos/retry"
    assert client.post(retry).status_code == 403
    assert _post(client, retry).status_code == 303
    _publish(photo)
    _publish(photo)
    assert len(writes) == len(set(writes)) == 3
    assert _temporary(photo) == 0
    assert not query("SELECT photo_id FROM photo_publications")
    assert len(query("SELECT id FROM moderation_decisions")) == 1
    assert client.get(page).status_code == 200
    assert client.get(f"/media/public/photos/{photo}/medium.webp").status_code == 200


def test_crash_and_lost_message_reconciled_without_repeating_put(client, monkeypatch) -> None:
    _, _, photo = _approved(client)
    storage = get_file_storage()
    save = storage.save
    writes = []

    def crash(key, content, content_type):
        save(key, content, content_type)
        writes.append(key)
        if len(writes) == 3:
            raise RuntimeError("Воркер остановился")

    monkeypatch.setattr(storage, "save", crash)
    with pytest.raises(RuntimeError, match="остановился"):
        _publish(photo)
    assert _temporary(photo) == 3
    scheduled = []
    monkeypatch.setattr(worker.publish_requested_photo, "delay", lambda photo_id: scheduled.append(photo_id))
    worker.reconcile_photos()
    assert not scheduled
    _expire_lease()
    worker.reconcile_photos()
    assert scheduled == [photo]
    _publish(photo)
    assert len(writes) == 3 and _temporary(photo) == 0
    assert not query("SELECT photo_id FROM photo_publications")


def test_outbox_failure_rolls_back_approval_and_journal(client, monkeypatch) -> None:
    point = seller_with_approved_trade_point(client)
    photo = _upload(client)
    product = product_id_from(add_product(client, point, photo_ids=[photo]))
    _admin_signs_in(client)

    def fail(*args):
        raise RuntimeError("Событие не сохранено")

    monkeypatch.setattr(photo_publication, "add_event", fail)
    with pytest.raises(RuntimeError, match="Событие не сохранено"):
        _approve_product(client, product)
    assert _status("products", product) == "pending"
    assert not query("SELECT id FROM moderation_decisions")
    assert not query("SELECT photo_id FROM photo_publications")
    assert not _files(photo) and _temporary(photo) == 3


@pytest.mark.parametrize("change", ["delete", "version", "replace", "owner"])
def test_changed_during_put_cleans_partial_sizes_and_never_sends_replacement(client, monkeypatch, change) -> None:
    point = seller_with_approved_trade_point(client)
    photo, replacement = _upload(client), _upload(client)
    product = product_id_from(add_product(client, point, photo_ids=[photo]))
    _admin_signs_in(client)
    _approve_product(client, product)
    storage = get_file_storage()
    save = storage.save
    writes = []

    def change_during_save(key, content, content_type):
        save(key, content, content_type)
        writes.append(key)
        if change == "delete":
            query("DELETE FROM products WHERE id=:id", id=uuid.UUID(product))
        elif change == "version":
            query("UPDATE products SET moderation_requested_at=now()")
        elif change == "replace":
            query("UPDATE product_photos SET photo_id=:id", id=uuid.UUID(replacement))
        else:
            query("UPDATE photos SET uploaded_by=NULL WHERE id=:id", id=uuid.UUID(photo))

    monkeypatch.setattr(storage, "save", change_during_save)
    _publish(photo)
    assert len(writes) == 1
    assert not _files(photo) and not _files(replacement)
    assert _temporary(photo) == _temporary(replacement) == 3
    assert not query("SELECT photo_id FROM photo_publications")


def test_shared_photo_survives_removal_of_one_product_and_is_not_uploaded_twice(client) -> None:
    point = seller_with_approved_trade_point(client)
    photo = _upload(client)
    first, second = [product_id_from(add_product(client, point, photo_ids=[photo])) for _ in range(2)]
    _admin_signs_in(client)
    for product in (first, second, second):
        assert _approve_product(client, product).status_code == 303
    assert len(query("SELECT photo_id FROM photo_publications")) == 1
    assert len(query("SELECT payload FROM outbox_events WHERE name='catalog.photo_publication_requested'")) == 1
    query("DELETE FROM products WHERE id=:id", id=uuid.UUID(first))
    _publish(photo)
    assert _files(photo) == set(COPY_NAMES)
    assert client.get(f"/{trade_point_slug(point)}/products/{second}").status_code == 200
    _seller_signs_in(client)
    third = product_id_from(add_product(client, point, photo_ids=[photo]))
    _admin_signs_in(client)
    _approve_product(client, third)
    assert not query("SELECT photo_id FROM photo_publications")


@pytest.mark.parametrize("during", [True, False])
def test_withdrawal_stops_delivery_and_removes_all_sizes(client, monkeypatch, during) -> None:
    point, product, photo = _approved(client)
    page = f"/{trade_point_slug(point)}/products/{product}"
    assert client.post(WITHDRAW, data={"photo_id": photo}).status_code == 403
    storage = get_file_storage()
    save = storage.save

    def withdraw_in_flight(key, content, content_type):
        save(key, content, content_type)
        assert "photo_withdrawn" in _withdraw(client, photo).headers["location"]

    if during:
        monkeypatch.setattr(storage, "save", withdraw_in_flight)
    _publish(photo)
    if not during:
        assert client.get(page).status_code == 200
        _seller_signs_in(client)
        assert _withdraw(client, photo).headers["location"] == "/account"
        assert client.get(page).status_code == 200
        _admin_signs_in(client)
        assert "photo_withdrawn" in _withdraw(client, photo).headers["location"]
        assert client.get(page).status_code == 404
        assert _files(photo) == set(COPY_NAMES)
        remove = storage.delete

        def failed_delete(key):
            raise FileStorageError("Нет ответа на удаление")

        monkeypatch.setattr(storage, "delete", failed_delete)
        _publish(photo)
        assert query("SELECT failures FROM photo_publications")[0]["failures"] == 1
        monkeypatch.setattr(storage, "delete", remove)
        _expire_lease()
        _publish(photo)
    assert not _files(photo) and _temporary(photo) == 0
    _check_removal_later(photo, timedelta(days=2))
    assert not query("SELECT photo_id FROM photo_publications")
    assert query("SELECT withdrawn_by FROM photos WHERE withdrawn_at IS NOT NULL")[0]["withdrawn_by"]
    assert client.get(page).status_code == 404
    _seller_signs_in(client)
    assert client.get(f"/account/media/photos/{photo}/small.webp").status_code == 404
    assert add_product(client, point, photo_ids=[photo]).status_code != 303


def test_withdrawal_between_retry_read_and_write_prevents_put(client, monkeypatch) -> None:
    _, _, photo = _approved(client)
    query("UPDATE photo_publications SET failures=1")
    storage = get_file_storage()
    read = storage.read

    def withdraw_before_reply(key, limit):
        monkeypatch.setattr(storage, "read", read)
        assert "photo_withdrawn" in _withdraw(client, photo).headers["location"]
        return read(key, limit)

    monkeypatch.setattr(storage, "read", withdraw_before_reply)
    monkeypatch.setattr(storage, "save", lambda *args: pytest.fail("Запись после изъятия"))
    _publish(photo)
    assert not _files(photo) and _temporary(photo) == 0
    _check_removal_later(photo, timedelta(days=2))
    assert not query("SELECT photo_id FROM photo_publications")


def test_late_put_after_withdrawal_is_reconciled_again(client, monkeypatch) -> None:
    _, _, photo = _approved(client)
    storage = get_file_storage()
    save = storage.save

    def late_put(key, content, content_type):
        _expire_lease()
        _withdraw(client, photo)
        _publish(photo)
        assert query("SELECT photo_id FROM photo_publications")
        save(key, content, content_type)

    monkeypatch.setattr(storage, "save", late_put)
    _publish(photo)
    assert len(_files(photo)) == 1
    assert client.get(f"/media/public/photos/{photo}/small.webp").status_code == 404
    _publish(photo)
    assert not _files(photo)
    _check_removal_later(photo, timedelta(days=2))
    assert not _files(photo) and not query("SELECT photo_id FROM photo_publications")


@pytest.mark.parametrize("crash", [False, True], ids=["lost-response", "lost-worker"])
def test_withdrawal_cleans_late_put_without_original_worker(client, monkeypatch, crash) -> None:
    _, product, photo = _approved(client)
    storage = get_file_storage()
    save = storage.save
    sent = []

    class WorkerStopped(Exception):
        pass

    def delayed_put(*args):
        sent.append(args)
        if not crash:
            raise FileStorageError("Потерян ответ PUT")
        _expire_lease()
        assert _withdraw(client, photo).status_code == 303
        _publish(photo)
        save(*args)
        raise WorkerStopped()

    monkeypatch.setattr(storage, "save", delayed_put)
    if crash:
        with pytest.raises(WorkerStopped):
            _publish(photo)
    else:
        _publish(photo)
        assert _withdraw(client, photo).status_code == 303
        _publish(photo)
        save(*sent[0])
    assert len(sent) == len(_files(photo)) == 1
    assert client.get(f"/media/public/photos/{photo}/small.webp").status_code == 404
    query("DELETE FROM products WHERE id=:id", id=uuid.UUID(product))
    _set_unused_since(photo, NOW - TWO_WEEKS)
    assert _clean_up() == 0
    _check_removal_later(photo, service.LEASE + timedelta(seconds=2))
    assert not _files(photo)
    save(*sent[0])
    _check_removal_later(photo, timedelta(days=1))
    assert not _files(photo) and not query("SELECT photo_id FROM photo_publications")
    # Даже после завершения сверки администратор может потребовать её снова.
    save(*sent[0])
    assert _withdraw(client, photo).status_code == 303
    _publish(photo)
    assert not _files(photo) and len(sent) == 1
    save(*sent[0])
    _set_unused_since(photo, NOW - timedelta(days=2))
    with monkeypatch.context() as broken:
        broken.setattr(storage, "delete", lambda key: None)
        assert _clean_up() == 0 and _files(photo)
        assert query("SELECT id FROM photos WHERE id=:id AND withdrawn_at IS NOT NULL", id=uuid.UUID(photo))
    assert _clean_up() == 1 and not _files(photo)


def test_s3_partial_failure_retry_and_verified_removal(client, monkeypatch, cloud) -> None:
    storage = S3FileStorage()
    monkeypatch.setattr(service, "get_file_storage", lambda: storage)
    cloud.objects = {}
    _, _, photo = _approved(client)
    assert not cloud.requests
    cloud.statuses = [200, 403]
    _publish(photo)
    assert len(cloud.objects) == 1 and _temporary(photo) == 3
    _expire_lease()
    _publish(photo)
    assert len(cloud.objects) == 3 and _temporary(photo) == 0
    assert sum(request.method == "PUT" for request in cloud.requests) == 4
    assert "photo_withdrawn" in _withdraw(client, photo).headers["location"]
    _publish(photo)
    assert not cloud.objects
    storage.save(f"published/photos/{photo}/small.webp", b"late", "image/webp")
    _check_removal_later(photo, timedelta(days=2))
    assert not cloud.objects and not query("SELECT photo_id FROM photo_publications")
    assert [r.method for r in cloud.requests[-12:]] == ["DELETE", "GET"] * 6
    assert all("/published/photos/" in r.path for r in cloud.requests[-12:-6])


def test_withdrawn_shared_photo_cannot_be_approved_or_reused_during_edit(client) -> None:
    point, first, photo = _approved(client)
    _publish(photo)
    _seller_signs_in(client)
    second = product_id_from(add_product(client, point, photo_ids=[photo]))
    _admin_signs_in(client)
    assert "photo_withdrawn" in _withdraw(client, photo).headers["location"]
    queue = client.get("/account/moderation/products")
    assert "Фото изъято" in queue.text and f"products/{second}/approve" not in queue.text
    assert _approve_product(client, second).status_code == 409
    assert _status("products", second) == "pending"
    _seller_signs_in(client)
    for product in (first, second):
        response = client.get(f"/account/points/{point}/products/{product}/edit")
        assert response.status_code == 200 and photo not in response.text
    assert photo not in client.get(f"/account/points/{point}").text
    preview = client.get(f"/account/points/{point}/preview")
    assert preview.status_code == 200 and photo not in preview.text
    replacement = _upload(client)
    assert _edit_product(client, point, first, photo_ids=[replacement]).status_code == 303
    assert _status("products", first) == "pending"
    _publish(photo)
    assert not _files(photo) and not _files(replacement)


def test_rejected_and_expired_decisions_never_start_delivery(client) -> None:
    point = seller_with_approved_trade_point(client)
    photo, replacement = _upload(client), _upload(client)
    product = product_id_from(add_product(client, point, photo_ids=[photo]))
    before = _requested_at("products", product)
    assert _edit_product(client, point, product, photo_ids=[replacement]).status_code == 303
    _admin_signs_in(client)
    assert _approve_product(client, product, before).status_code == 409
    assert _reject_product(client, product).status_code == 303
    assert not query("SELECT photo_id FROM photo_publications")
    assert not query("SELECT payload FROM outbox_events WHERE name='catalog.photo_publication_requested'")
    assert not _files(photo) and not _files(replacement)


def test_cleanup_respects_even_an_orphaned_job_until_reconciliation(client) -> None:
    _, product, photo = _approved(client)
    query("DELETE FROM products WHERE id=:id", id=uuid.UUID(product))
    _set_unused_since(photo, NOW - TWO_WEEKS)
    assert _clean_up() == 0
    assert _temporary(photo) == 3
    _publish(photo)
    assert not query("SELECT photo_id FROM photo_publications")
    assert not _files(photo)
    _set_unused_since(photo, NOW - TWO_WEEKS)
    assert _clean_up() == 1
    assert _temporary(photo) == 0


def test_activity_and_storefront_wait_for_every_photo(client) -> None:
    set_activity_threshold(1)
    point = seller_with_approved_trade_point(client)
    first, second = _upload(client), _upload(client)
    product = product_id_from(add_product(client, point, photo_ids=[first, second]))
    _admin_signs_in(client)
    _approve_product(client, product)
    page = f"/{trade_point_slug(point)}/products/{product}"
    _publish(first)
    assert not _active() and client.get(page).status_code == 404
    assert client.get(f"/media/public/photos/{first}/medium.webp").status_code == 404
    _publish(second)
    assert point in _active() and client.get(page).status_code == 200
    _withdraw(client, first)
    assert not _active() and client.get(page).status_code == 404


def test_point_waits_for_gallery_and_avatar(client) -> None:
    register(client)
    confirm_email()
    gallery, avatar = _upload(client), _upload(client)
    point = trade_point_id_from(create_trade_point(client, photo_ids=[gallery], avatar_photo_id=avatar))
    _admin_signs_in(client)
    _approve_trade_point(client, point)
    shop = "/" + trade_point_slug(point)
    assert len(query("SELECT photo_id FROM photo_publications")) == 2
    _publish(gallery)
    assert _temporary(gallery) == 0 and client.get(shop).status_code == 404
    _publish(avatar)
    assert _temporary(avatar) == 0 and client.get(shop).status_code == 200
    assert "photo_withdrawn" in _withdraw(client, avatar).headers["location"]
    assert client.get(shop).status_code == 404


def test_banner_waits_for_its_photo(client) -> None:
    point = seller_with_approved_trade_point(client)
    product = _add(client, point)
    photo = _upload(client)
    today = datetime.now(DISPLAY_TIMEZONE).date().isoformat()
    title = "Летние предложения"
    response = _post(client, f"/account/points/{point}/banner", title=title, photo_ids=photo,
                     first_day=today, last_day=today, target="product:" + product)
    assert response.status_code == 303
    _admin_signs_in(client)
    banner = str(query("SELECT id FROM storefront_banners")[0]["id"])
    version = _requested_at("storefront_banners", banner)
    assert _post(client, f"/account/moderation/banners/{banner}/approve", requested_at=version).status_code == 303
    shop = "/" + trade_point_slug(point)
    assert title not in client.get(shop).text
    _publish(photo)
    assert title in client.get(shop).text
    assert "photo_withdrawn" in _withdraw(client, photo).headers["location"]
    assert title not in client.get(shop).text
