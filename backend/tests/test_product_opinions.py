"""Второе мнение каталога с реальными формами, outbox и изолированной PostgreSQL."""

import asyncio
import uuid
from dataclasses import dataclass, replace
from datetime import datetime

import pytest
from conftest import (
    add_product,
    csrf_token_from,
    deliver_outbox_events,
    product_id_from,
    query,
    seller_with_approved_trade_point,
)
from fastapi.testclient import TestClient
from test_moderation import (
    PRODUCT_QUEUE,
    _admin_signs_in,
    _approve_product,
    _reject_product,
    _requested_at,
    _status,
)
from test_photo_publication import _upload
from test_product_assistance_jobs import LocalDescriber, _assert_no_open_transaction, _usage, prepare_scenario

from app.core.ai_models import ModelKey
from app.core.database import worker_session
from app.main import app
from app.modules.catalog.domain.opinion_settings import OpinionLimitReached, ReviewModels
from app.modules.catalog.domain.product_reviewer import (
    Opinion,
    ProductReviewer,
    Recommendation,
    ReviewRequest,
    ReviewSignal,
    SignalReason,
)
from app.modules.catalog.subscribers import review_requested_product as subscriber
from app.modules.management_app.features.moderation import pages
from app.modules.management_app.features.moderation.opinions import ask_for_opinion
from app.modules.product_by_photo.dependencies import available_models
from app.modules.product_by_photo.subscribers import process_requested_job as assistant

MODELS = ReviewModels(frozenset({ModelKey.YANDEX_GLM, ModelKey.YANDEX_FLASH}))
SETTINGS = f"{PRODUCT_QUEUE}/opinion-settings"


class Reviewer(ProductReviewer):
    def __init__(self) -> None:
        self.calls = []
        self.signals = (ReviewSignal(SignalReason.ADVERTISING, "photo", 2),)
        self.recommendation = Recommendation.RISK

    def review(self, request: ReviewRequest) -> Opinion:
        _assert_no_open_transaction()
        self.calls.append(request)
        return Opinion(
            self.recommendation, self.signals, tuple(request.fields), tuple(range(1, len(request.photos) + 1)),
        )


@dataclass
class Queue:
    client: TestClient
    product: str
    other: str
    photos: list[str]
    csrf: str
    requested_at: str
    reviewer: Reviewer

    def save(self, **changes):
        form = {
            "csrf_token": self.csrf, "enabled": "on", "provider": "yandex_ai_studio", "model": "yandex_glm",
            "version": "1", "daily_limit": "1",
        }
        return self.client.post(SETTINGS, data=form | changes, follow_redirects=False)

    def ask(self, **changes):
        form = {"csrf_token": self.csrf, "requested_at": self.requested_at, "version": "2"}
        return self.client.post(f"{PRODUCT_QUEUE}/{self.product}/opinion", data=form | changes, follow_redirects=False)


@pytest.fixture
def queue(client, monkeypatch, sent_letters):
    point = seller_with_approved_trade_point(client)
    photos = [_upload(client), _upload(client)]
    product = product_id_from(add_product(client, point, photo_ids=photos, name="Стул для кухни"))
    other = product_id_from(add_product(client, point, photo_ids=[photos[1]], name="Другой товар"))
    requested_at = _requested_at("products", product)
    reviewer = Reviewer()
    monkeypatch.setattr(pages, "available_review_models", lambda: MODELS)
    monkeypatch.setattr(subscriber, "review_models", lambda: MODELS)

    def build(key):
        assert key == ModelKey.YANDEX_GLM
        return reviewer

    monkeypatch.setattr(subscriber, "get_reviewer", build)
    _admin_signs_in(client)
    return Queue(client, product, other, photos, csrf_token_from(client, PRODUCT_QUEUE), requested_at, reviewer)


def _job():
    job, = query("SELECT * FROM product_opinions")
    return job


def test_pilot_needs_admin_permission_and_valid_settings(client, monkeypatch):
    point = seller_with_approved_trade_point(client)
    product = product_id_from(add_product(client, point))
    csrf = csrf_token_from(client, "/account")
    requested = _requested_at("products", product)
    form = {"csrf_token": csrf, "version": "1", "requested_at": requested}
    client.post(SETTINGS, data=form | {"enabled": "on", "model": "yandex_flash", "provider": "yandex_ai_studio",
                                     "daily_limit": "5"})
    client.post(f"{PRODUCT_QUEUE}/{product}/opinion", data=form)
    assert not query("SELECT id FROM product_opinions")
    _admin_signs_in(client)
    case = Queue(client, product, "", [], csrf_token_from(client, PRODUCT_QUEUE), requested, Reviewer())
    assert case.save().status_code == 409
    assert "Получить второе мнение" not in client.get(PRODUCT_QUEUE).text
    monkeypatch.setattr(pages, "available_review_models", lambda: MODELS)
    assert case.ask(version="1").status_code == 409
    for changes in ({"provider": "deepseek"}, {"model": "unknown"}, {"daily_limit": "-1"}, {"daily_limit": "0"}):
        assert case.save(**changes).status_code == 400
    assert case.save(csrf_token="broken").status_code != 303
    assert case.save().status_code == 303
    assert case.save().status_code == 409
    assert case.ask(csrf_token="broken").status_code != 202
    assert case.ask(version="1").status_code == 409
    assert not query("SELECT id FROM product_opinions")
    assert query("SELECT enabled, model FROM product_assistance_settings") == [{"enabled": False, "model": "primary"}]


def test_assisted_card_is_reviewed_only_after_submission_with_final_text_and_all_photos(
    client, monkeypatch, sent_letters,
):
    helper = prepare_scenario(client)
    ready = replace(available_models(), ready=frozenset({ModelKey.PRIMARY}))
    monkeypatch.setitem(app.dependency_overrides, available_models, lambda: ready)
    monkeypatch.setattr(assistant, "get_describer", lambda route: LocalDescriber())
    job = helper.start(client)
    deliver_outbox_events()
    suggestion = client.get(f"{helper.path}/jobs/{job}").json()["result"]["suggestion"]
    assert not query("SELECT id FROM product_opinions")
    initial_usage = _usage()
    photos = [helper.photo, _upload(client)]
    name = suggestion["name"] + " с зажимом"
    product = product_id_from(add_product(client, str(helper.point), name=name, photo_ids=photos))
    assert not query("SELECT id FROM product_opinions")
    _admin_signs_in(client)
    fake = Reviewer()
    fake.signals = (ReviewSignal(SignalReason.UNCLEAR, "name", None),)
    monkeypatch.setattr(pages, "available_review_models", lambda: MODELS)
    monkeypatch.setattr(subscriber, "review_models", lambda: MODELS)
    monkeypatch.setattr(subscriber, "get_reviewer", lambda key: fake)
    case = Queue(
        client, product, "", photos, csrf_token_from(client, PRODUCT_QUEUE), _requested_at("products", product), fake,
    )
    assert case.save().status_code == 303 and case.ask().status_code == 202
    deliver_outbox_events()
    request, = fake.calls
    assert request.fields["name"] == name and len(request.photos) == 2
    assert "Название —" in client.get(PRODUCT_QUEUE).text
    assert _usage() == initial_usage and _status("products", product) == "pending"
    assert _reject_product(client, product).status_code == 303
    assert "Совпадений — 1" in client.get(PRODUCT_QUEUE).text


def test_admin_receives_advice_only_once_and_decides_independently(queue):
    assert queue.save().status_code == 303
    before = queue.client.get(PRODUCT_QUEUE)
    assert before.headers["cache-control"] == "no-store" and "Получить второе мнение" in before.text
    for _ in range(2):
        response = queue.ask()
        assert response.status_code == 202 and "Готовим второе мнение" in response.text
    job = _job()
    assert job["started_at"] is None
    assert query("SELECT payload FROM outbox_events WHERE name='catalog.product_opinion_requested'") == [
        {"payload": {"opinion_id": str(job["id"])}}
    ]
    deliver_outbox_events()
    subscriber.review_requested_product(str(job["id"]))
    assert queue.ask().status_code == 202
    request, = queue.reviewer.calls
    assert request.fields["name"] == "Стул для кухни"
    assert set(request.fields) == {"name", "brand", "origin", "description"}
    assert request.photos == tuple(
        query(
            "SELECT content FROM temporary_photo_files WHERE photo_id=:id AND size='large'", id=uuid.UUID(photo),
        )[0]["content"]
        for photo in queue.photos
    )
    job = _job()
    assert job["state"] == "ready" and job["started_at"] and "Стул" not in repr(job)
    assert job["signals"] == [{"reason": "contacts_on_photo", "target": "photo", "index": 2}]
    assert not query("SELECT id FROM moderation_decisions")
    assert not query("SELECT photo_id FROM photo_publications")
    assert not query("SELECT id FROM photos WHERE review_requested_at IS NOT NULL")
    assert not query("SELECT used FROM product_assistance_seller_usage")
    assert not query("SELECT fills_used FROM product_assistance_project_usage")
    assert _status("products", queue.product) == "pending"
    html = queue.client.get(PRODUCT_QUEUE).text
    assert "Фото №2 —" in html and "Контакты или реклама на фото" in html
    assert "Сегодня начато 1 из 1" in html
    assert _approve_product(queue.client, queue.product).status_code == 303
    assert "Ложных тревог — 1" in queue.client.get(PRODUCT_QUEUE).text
    assert query("SELECT moderator_kind FROM moderation_decisions") == [{"moderator_kind": "admin"}]


def test_reorder_hides_photo_pointers_but_comparison_keeps_the_same_submission(queue):
    assert queue.save().status_code == 303 and queue.ask().status_code == 202
    deliver_outbox_events()
    assert "Фото №2 —" in queue.client.get(PRODUCT_QUEUE).text
    query("UPDATE product_photos SET position=10-position WHERE product_id=:id", id=uuid.UUID(queue.product))
    assert "Актуального второго мнения нет" in queue.client.get(PRODUCT_QUEUE).text
    assert _approve_product(queue.client, queue.product).status_code == 303
    html = queue.client.get(PRODUCT_QUEUE).text
    assert "Ложных тревог — 1" in html and "После перестановки фото общий вывод учитывается" in html


@pytest.mark.parametrize("recommendation,label", [
    (Recommendation.CLEAR, "Возможных пропусков — 1"), (Recommendation.UNCERTAIN, "Без вывода — 1"),
])
def test_moderator_can_reject_regardless_of_opinion(queue, recommendation, label):
    queue.reviewer.recommendation, queue.reviewer.signals = recommendation, ()
    queue.save()
    queue.ask()
    deliver_outbox_events()
    assert _status("products", queue.product) == "pending"
    assert _reject_product(queue.client, queue.product).status_code == 303
    assert label in queue.client.get(PRODUCT_QUEUE).text


@pytest.mark.parametrize("change", ["edit", "hide", "delete", "disable", "withdraw", "expire", "reorder"])
def test_worker_rechecks_access_before_spending(queue, change):
    queue.save()
    queue.ask()
    product = uuid.UUID(queue.product)
    if change == "edit":
        query("UPDATE products SET moderation_requested_at=now(), name='Другой' WHERE id=:id", id=product)
    elif change == "hide":
        query("UPDATE products SET is_hidden=true WHERE id=:id", id=product)
    elif change == "delete":
        query("DELETE FROM products WHERE id=:id", id=product)
    elif change == "disable":
        assert queue.save(version="2", enabled="").status_code == 303
    elif change == "withdraw":
        query("UPDATE photos SET withdrawn_at=now() WHERE id=:id", id=uuid.UUID(queue.photos[0]))
    elif change == "expire":
        query("UPDATE product_opinions SET expires_at=now()")
    else:
        query("UPDATE product_photos SET position=10-position WHERE product_id=:id", id=product)
    deliver_outbox_events()
    assert not queue.reviewer.calls
    assert _job()["state"] == "stale" and _job()["started_at"] is None


@pytest.mark.parametrize("outcome", ["manual", "edit", "error", "incomplete"])
def test_no_repeat_after_start_or_stale_result(queue, outcome, monkeypatch, caplog):
    queue.save()
    queue.ask()
    original = queue.reviewer.review

    def review(request):
        result = original(request)
        if outcome == "manual":
            assert _approve_product(queue.client, queue.product).status_code == 303
        elif outcome == "edit":
            query("UPDATE products SET moderation_requested_at=now() WHERE id=:id", id=uuid.UUID(queue.product))
        elif outcome == "error":
            raise RuntimeError("untrusted-sensitive-reply")
        elif outcome == "incomplete":
            return Opinion(Recommendation.CLEAR, (), tuple(request.fields), (1,))
        return result

    monkeypatch.setattr(queue.reviewer, "review", review)
    deliver_outbox_events()
    job = _job()
    subscriber.review_requested_product(str(job["id"]))
    assert len(queue.reviewer.calls) == 1
    assert job["started_at"] and job["recommendation"] is None and not job["signals"]
    assert job["state"] == ("stale" if outcome in ("manual", "edit") else "failed")
    page = queue.client.get(PRODUCT_QUEUE)
    assert "untrusted-sensitive-reply" not in caplog.text + page.text + repr(job)
    assert "Ложных тревог — 0" in page.text and "Есть замечания" not in page.text
    if outcome in ("error", "incomplete"):
        assert "Актуального второго мнения нет" in page.text and queue.ask().status_code == 202


def test_race_for_last_call_and_expiration(queue):
    queue.save()
    other_version = _requested_at("products", queue.other)

    async def submit(product, requested):
        async with worker_session() as session:
            try:
                await ask_for_opinion(session, uuid.UUID(product), datetime.fromisoformat(requested), "2", MODELS)
            except OpinionLimitReached:
                return False
            return True

    async def race():
        return await asyncio.gather(submit(queue.product, queue.requested_at), submit(queue.other, other_version))

    assert sorted(asyncio.run(race())) == [False, True]
    job = _job()
    if str(job["product_id"]) == queue.product:
        queue.product, queue.requested_at = queue.other, other_version
    response = queue.ask()
    assert response.status_code == 429 and int(response.headers["retry-after"]) > 0
    query("UPDATE product_opinions SET expires_at=now()")
    assert queue.ask().status_code == 202
    deliver_outbox_events()
    assert len(queue.reviewer.calls) == 1


def test_missing_size_does_not_send_partial_materials_or_spend(queue):
    queue.save()
    queue.ask()
    query("DELETE FROM temporary_photo_files WHERE photo_id=:id AND size='large'", id=uuid.UUID(queue.photos[0]))
    deliver_outbox_events()
    assert _job()["state"] == "failed" and _job()["started_at"] is None
    assert not queue.reviewer.calls
    assert "Сегодня начато 0 из 1, в резерве 0" in queue.client.get(PRODUCT_QUEUE).text


def test_clear_on_a_set_does_not_cover_another_product_with_a_shared_photo(queue):
    queue.reviewer.recommendation = Recommendation.CLEAR
    queue.reviewer.signals = ()
    assert queue.save(daily_limit="2").status_code == 303
    assert queue.ask().status_code == 202
    deliver_outbox_events()
    assert _job()["recommendation"] == "clear"

    other = replace(queue, product=queue.other, requested_at=_requested_at("products", queue.other))
    assert other.ask().status_code == 202
    deliver_outbox_events()
    first, second = queue.reviewer.calls
    assert second.fields["name"] == "Другой товар"
    assert second.photos == (first.photos[1],)
    assert _status("products", queue.product) == _status("products", queue.other) == "pending"


def test_current_approval_and_reorder_do_not_reuse_wrong_photo_number(queue):
    queue.save()
    queue.ask()
    deliver_outbox_events()
    assert "Фото №2 —" in queue.client.get(PRODUCT_QUEUE).text
    query("UPDATE product_photos SET position=10-position WHERE product_id=:id", id=uuid.UUID(queue.product))
    page = queue.client.get(PRODUCT_QUEUE)
    assert "Фото №2 —" not in page.text and "Актуального второго мнения нет" in page.text
    assert _approve_product(queue.client, queue.product).status_code == 303
    assert not queue.ask().is_success
    assert len(queue.reviewer.calls) == 1


def test_seller_edit_allows_only_new_version_and_never_charges_old_form(queue):
    queue.save(daily_limit="2")
    queue.ask()
    deliver_outbox_events()
    query("UPDATE products SET moderation_requested_at=now(), name='Новая версия' WHERE id=:id",
          id=uuid.UUID(queue.product))
    assert queue.ask().status_code == 409
    assert "Есть замечания" not in queue.client.get(PRODUCT_QUEUE).text
    queue.requested_at = _requested_at("products", queue.product)
    assert queue.ask().status_code == 202
    deliver_outbox_events()
    assert [item.fields["name"] for item in queue.reviewer.calls] == ["Стул для кухни", "Новая версия"]
    assert len(query("SELECT id FROM product_opinions WHERE started_at IS NOT NULL")) == 2


def test_operator_cannot_send_photo_awaiting_manual_privacy_review(queue):
    queue.save()
    query("UPDATE photos SET review_requested_at=now() WHERE id=:id", id=uuid.UUID(queue.photos[0]))
    assert queue.ask().status_code == 409 and not query("SELECT id FROM product_opinions")
    assert "Для второго мнения нужны все фотографии" in queue.client.get(PRODUCT_QUEUE).text
    assert not queue.reviewer.calls
