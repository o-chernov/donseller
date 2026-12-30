"""Серверный путь выбранных снимков. Тестовые права и локальное описание без облака."""

import asyncio
import uuid
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta

import pytest
from assistance_tariff import use_pro
from conftest import (
    add_product,
    approved_content,
    csrf_token_from,
    deliver_outbox_events,
    insert_photo,
    new_photo_id,
    product_id_from,
    query,
    seller_with_approved_trade_point,
    sign_in_as,
    signed_in_user_id,
    wait_until_blocked,
)
from fastapi.testclient import TestClient
from photo_files import jpeg

from app import worker
from app.core.database import worker_session
from app.core.file_storage import get_file_storage
from app.core.outbox import relay_outbox_events
from app.core.rate_limit import InMemoryRateLimiter
from app.main import app
from app.modules.catalog.domain.errors import TradePointNotFound
from app.modules.catalog.domain.trade_point import find_seller_trade_point
from app.modules.catalog.features.publish_photo.service import publish_photo
from app.modules.product_by_photo.dependencies import available_models
from app.modules.product_by_photo.domain import job as jobs
from app.modules.product_by_photo.domain.access import ensure_job_owner, find_job_settings
from app.modules.product_by_photo.domain.errors import DailyLimitReached, PhotoRisk
from app.modules.product_by_photo.domain.events import ProductByPhotoEvent
from app.modules.product_by_photo.domain.job import JobResult, JobState
from app.modules.product_by_photo.domain.product_describer import (
    DescriptionRequest,
    DescriptionResult,
    MaterialSignal,
    MaterialStatus,
    ProductDescriber,
    ProductSuggestion,
    RiskReason,
    RiskSource,
)
from app.modules.product_by_photo.domain.settings import DescriptionModelKey
from app.modules.product_by_photo.domain.usage import PaidStep
from app.modules.product_by_photo.features.expire_jobs.service import expire_jobs
from app.modules.product_by_photo.features.process_job import service as processing
from app.modules.product_by_photo.subscribers import process_requested_job as subscriber
from app.modules.seller_app.domain.assistance_action import issue_assistance_action
from app.modules.seller_app.features.edit_trade_point.service import delete_seller_trade_point
from app.modules.seller_app.features.read_photo_job import api as read_api
from app.modules.seller_app.features.request_product_suggestion import api as submit_api
from app.modules.seller_app.features.request_product_suggestion.service import (
    SuggestionSubmission,
    request_product_suggestion,
)


@dataclass(frozen=True)
class Scenario:
    seller: uuid.UUID
    point: uuid.UUID
    photo: str
    csrf: str
    action: str
    key: str

    @property
    def path(self) -> str:
        return f"/api/points/{self.point}/product-by-photo"

    def fields(self) -> dict[str, str]:
        return {
            "action_token": self.action, "request_key": self.key,
            "settings_version": "1", "photo_ids": self.photo,
        }

    def send(self, client: TestClient, **changes: str):
        data = {**self.fields(), **changes}
        return client.post(
            self.path + "/suggestions", headers={"X-CSRF-Token": self.csrf},
            files={key: (None, value) for key, value in data.items()},
        )

    def start(self, client: TestClient) -> str:
        response = self.send(client)
        assert response.status_code == 202, response.text
        return response.json()["job_id"]

    def send_angles(self, client: TestClient, photos: list[str]):
        data = self.fields()
        del data["photo_ids"]
        fields = [(key, (None, value)) for key, value in data.items()]
        return client.post(
            self.path + "/suggestions", headers={"X-CSRF-Token": self.csrf},
            files=fields + [("photo_ids", (None, photo)) for photo in photos],
        )


@pytest.fixture
def scenario(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> Scenario:
    ready = replace(available_models(), ready=frozenset({DescriptionModelKey.PRIMARY}))
    monkeypatch.setitem(app.dependency_overrides, available_models, lambda: ready)
    return prepare_scenario(client)


def prepare_scenario(client: TestClient) -> Scenario:
    """Одинаковая точка, загруженный снимок и подпись формы для обоих режимов."""
    point = uuid.UUID(seller_with_approved_trade_point(client))
    seller = signed_in_user_id()
    csrf = csrf_token_from(client, "/account")
    uploaded = client.post(
        "/api/photos", files={"file": ("sample.jpg", jpeg(800, 600), "image/jpeg")},
        headers={"X-CSRF-Token": csrf},
    )
    assert uploaded.status_code == 201
    query("UPDATE product_assistance_settings SET enabled=true, fills=3, descriptions=4")
    query("UPDATE product_assistance_policies SET daily_fill_limit=2, voice_allowed=false")
    return Scenario(
        seller, point, uploaded.json()["id"], csrf,
        issue_assistance_action(seller, point, datetime.now(UTC)), str(uuid.uuid4()),
    )


def _usage() -> tuple[int, ...]:
    row, = query(
        "SELECT fills_used, fills_reserved, descriptions_used, descriptions_reserved, "
        "transcriptions_used, transcriptions_reserved, used, reserved "
        "FROM product_assistance_project_usage JOIN product_assistance_seller_usage USING(period_start)"
    )
    return tuple(row.values())


def _jobs() -> list:
    return query("SELECT * FROM product_assistance_jobs")


def _medium_copy(photo_id: str) -> bytes:
    row, = query(
        "SELECT content FROM temporary_photo_files WHERE photo_id=:id AND size='medium'",
        id=uuid.UUID(photo_id),
    )
    return row["content"]


def _events() -> list:
    return query("SELECT payload FROM outbox_events WHERE name='product_by_photo.job_requested'")


class LocalDescriber(ProductDescriber):
    """Фиксирует только вызовы внутри теста. Результат проходит обычную проверку."""

    def __init__(self) -> None:
        self.calls: list[DescriptionRequest] = []

    def suggest(self, request: DescriptionRequest) -> DescriptionResult:
        self.calls.append(request)
        return DescriptionResult(
            MaterialStatus.CLEAR, (), ProductSuggestion("  Настольная   лампа ", request.categories[0].id, "<b>html</b>"),
        )


def test_one_photo_through_api_outbox_and_registered_worker(
    client: TestClient, scenario: Scenario, monkeypatch: pytest.MonkeyPatch, sent_letters,
) -> None:
    fake = LocalDescriber()
    monkeypatch.setattr(subscriber, "get_describer", lambda key: fake)
    response = scenario.send(client)
    assert response.status_code == 202, response.text
    assert response.headers["cache-control"] == "private, no-store"
    accepted = response.json()
    assert set(accepted) == {"job_id", "state", "access"}
    assert accepted["state"] == "pending" and accepted["access"]["remaining_fills"] == 1
    job_id = accepted["job_id"]
    assert _events() == [{"payload": {"job_id": job_id}}]
    assert _usage() == (0, 1, 0, 1, 0, 0, 0, 1)
    assert scenario.send(client).json() == accepted
    assert scenario.send(client, photo_ids=new_photo_id()).status_code == 409
    assert len(_jobs()) == len(_events()) == 1
    path = f"{scenario.path}/jobs/{job_id}"
    assert client.get(path).json()["result"]["state"] == "pending"
    assert not fake.calls
    query("UPDATE product_assistance_settings SET target_length=300, version=2")
    deliver_outbox_events()
    worker.EVENT_SUBSCRIBERS[ProductByPhotoEvent.JOB_REQUESTED][0](job_id=job_id)
    request, = fake.calls
    assert request.settings.target_length == 180
    assert request.details is None
    assert request.photos == (_medium_copy(scenario.photo),)
    assert not query("SELECT * FROM product_assistance_job_photos")
    assert _usage() == (1, 0, 1, 0, 0, 0, 1, 0)

    result = client.get(path)
    assert result.status_code == 200 and result.headers["cache-control"] == "private, no-store"
    assert result.json()["result"] == {
        "state": "ready", "error_code": None, "photo_index": None,
        "suggestion": {"name": "Настольная лампа", "category_id": str(request.categories[0].id),
                       "description": None},
    }
    assert result.json()["access"]["settings_version"] == 2
    assert "medium.webp" not in result.text and "instruction" not in result.text
    assert scenario.send(client).json()["state"] == "ready"
    assert len(_events()) == 1
    assert not query("SELECT * FROM products")
    assert not query("SELECT * FROM moderation_decisions")
    assert client.get(f"{scenario.path}/jobs/{uuid.uuid4()}").status_code == 404


class PossibleContact(ProductDescriber):
    def suggest(self, request: DescriptionRequest) -> DescriptionResult:
        signal = MaterialSignal(RiskReason.CONTACT, RiskSource.PHOTO, len(request.photos))
        return DescriptionResult(MaterialStatus.RISK, (signal,), None)


def _process_risk(job: str) -> None:
    processing.process_job(
        uuid.UUID(job), get_describer=lambda route: PossibleContact(), read_file=lambda key, limit: key.encode(),
    )


def test_existing_photo_risk_blocks_new_action_but_not_receipt_or_manual_form(client, scenario) -> None:
    job = scenario.start(client)
    _process_risk(job)
    assert scenario.start(client) == job
    before = _usage()
    second = replace(scenario, key=str(uuid.uuid4()))
    response = second.send(client)
    assert response.status_code == 422
    error = response.json()["error"]
    assert error["code"] == PhotoRisk.code and error["params"] == {"photo_index": 1}
    assert len(_jobs()) == 1 and _usage() == before
    assert add_product(client, str(scenario.point), photo_ids=[scenario.photo]).status_code == 303
    query("UPDATE photos SET review_requested_at=NULL WHERE id=:id", id=uuid.UUID(scenario.photo))
    assert second.start(client) != job


@pytest.mark.parametrize("claimed", [False, True])
def test_risk_after_submission_stops_before_materials_or_spending(client, scenario, claimed) -> None:
    first = scenario.start(client)
    second = uuid.UUID(replace(scenario, key=str(uuid.uuid4())).start(client))
    if claimed:
        materials = asyncio.run(processing.claim_materials(second))
        assert materials is not None
    _process_risk(first)
    if claimed:
        assert not asyncio.run(processing.start_paid_step(materials.attempt, PaidStep.DESCRIPTION))
    else:
        assert asyncio.run(processing.claim_materials(second)) is None
    result = client.get(f"{scenario.path}/jobs/{second}").json()["result"]
    assert result == {"state": "failed", "error_code": PhotoRisk.code, "suggestion": None, "photo_index": 1}
    assert _usage() == (0, 0, 1, 0, 0, 0, 0, 0)


def test_signal_on_unsubmitted_photo_does_not_open_it_to_admin(
    client: TestClient, scenario: Scenario,
) -> None:
    _process_risk(scenario.start(client))
    mark, = query("SELECT review_requested_at FROM photos WHERE review_requested_at IS NOT NULL")
    client.cookies.clear()
    sign_in_as(client, "admin", "review@example.com")
    queue = "/account/moderation"
    assert scenario.photo not in client.get(queue).text
    assert client.get(f"/account/media/photos/{scenario.photo}/medium.webp").status_code == 404
    client.post(
        f"{queue}/photos/{scenario.photo}/dismiss-risk",
        data={"csrf_token": csrf_token_from(client, queue), "requested_at": mark["review_requested_at"].isoformat()},
    )
    assert query("SELECT id FROM photos WHERE review_requested_at IS NOT NULL")


def test_review_follows_selected_file_until_human_check(
    client: TestClient, scenario: Scenario, monkeypatch: pytest.MonkeyPatch,
) -> None:
    use_pro(monkeypatch, scenario.seller)
    other = new_photo_id()
    job = scenario.send_angles(client, [other, scenario.photo]).json()["job_id"]
    _process_risk(job)
    _process_risk(job)
    response = client.get(f"{scenario.path}/jobs/{job}")
    assert response.json()["result"] == {
        "state": "failed", "error_code": PhotoRisk.code, "suggestion": None, "photo_index": 2,
    }
    assert "possible_contact" not in response.text
    assert _usage() == (0, 0, 1, 0, 0, 0, 0, 0)
    assert not query("SELECT id FROM products") and not query("SELECT * FROM product_assistance_job_photos")
    mark, = query("SELECT id, review_requested_at FROM photos WHERE review_requested_at IS NOT NULL")
    assert str(mark["id"]) == scenario.photo
    query("DELETE FROM product_assistance_jobs")
    issue = f"/account/moderation/photos/{scenario.photo}/dismiss-risk"
    payload = {"requested_at": mark["review_requested_at"].isoformat(), "tab": "product"}
    response = client.post(issue, data={**payload, "csrf_token": scenario.csrf}, follow_redirects=False)
    assert "photo_checked" not in response.headers.get("location", "")
    assert query("SELECT id FROM photos WHERE review_requested_at IS NOT NULL")
    # Новое размещение с другим порядком. Сигнал не относится ко второму файлу.
    product = product_id_from(add_product(client, str(scenario.point), photo_ids=[scenario.photo, other]))
    row, = query("SELECT moderation_requested_at FROM products")
    client.cookies.clear()
    sign_in_as(client, "admin", "review@example.com")
    queue = "/account/moderation/products"
    csrf = csrf_token_from(client, queue)
    page = client.get(queue)
    assert "Фото №1 проверено" in page.text and "Фото №2 проверено" not in page.text
    assert issue in page.text and "Проверить фото после одобрения" not in page.text
    approve = f"{queue}/{product}/approve"
    decision = {"csrf_token": csrf, "requested_at": row["moderation_requested_at"].isoformat()}
    # В том числе по ранее открытой вкладке нельзя обойти разбор.
    assert client.post(approve, data=decision, follow_redirects=False).status_code != 303
    client.post(issue, data=payload)
    client.post(issue, data={**payload, "csrf_token": csrf, "requested_at": datetime.now(UTC).isoformat()})
    assert issue in client.get(queue).text and not query("SELECT id FROM moderation_decisions")
    result = client.post(issue, data={**payload, "csrf_token": csrf}, follow_redirects=False)
    assert result.status_code == 303 and result.headers["location"].startswith(queue)
    assert issue not in client.get(queue).text and not query("SELECT id FROM moderation_decisions")
    assert client.post(approve, data=decision, follow_redirects=False).status_code == 303


@pytest.mark.parametrize("delivered", [False, True])
def test_late_signal_needs_review_without_changing_published_product(
    client: TestClient, scenario: Scenario, sent_letters, delivered: bool,
) -> None:
    job = scenario.start(client)
    product = product_id_from(add_product(client, str(scenario.point), photo_ids=[scenario.photo]))
    row, = query("SELECT moderation_requested_at FROM products")
    queue = "/account/moderation/products"
    client.cookies.clear()
    sign_in_as(client, "admin", "late@example.com")
    csrf = csrf_token_from(client, queue)
    result = client.post(
        f"{queue}/{product}/approve", follow_redirects=False,
        data={"csrf_token": csrf, "requested_at": row["moderation_requested_at"].isoformat()},
    )
    assert result.status_code == 303
    if delivered:
        asyncio.run(publish_photo(uuid.UUID(scenario.photo)))
    _process_risk(job)
    assert "Проверить фото после одобрения" in client.get(queue).text
    deliver_outbox_events()
    assert query("SELECT moderation_status FROM products") == [{"moderation_status": "approved"}]
    assert len(query("SELECT id FROM moderation_decisions")) == 1
    assert client.get(f"/account/media/photos/{scenario.photo}/medium.webp").status_code == 200
    assert "Проверить фото после одобрения" in client.get(queue).text
    public = f"/media/public/photos/{scenario.photo}/medium.webp"
    if not delivered:
        assert client.get(public).status_code == 404
        mark, = query("SELECT review_requested_at FROM photos WHERE review_requested_at IS NOT NULL")
        client.post(
            f"/account/moderation/photos/{scenario.photo}/dismiss-risk",
            data={"requested_at": mark["review_requested_at"].isoformat(), "csrf_token": csrf},
        )
        deliver_outbox_events()
        assert client.get(public).status_code == 200
        return
    assert client.get(public).status_code == 200
    client.post("/account/moderation/photos/withdraw", data={"photo_id": scenario.photo, "csrf_token": csrf})
    assert not query("SELECT id FROM photos WHERE review_requested_at IS NOT NULL")
    assert client.get(f"/account/media/photos/{scenario.photo}/medium.webp").status_code == 404


@pytest.mark.parametrize("with_suggestion", [False, True], ids=["manual", "by-photo"])
def test_only_submitted_photos_enter_moderation(
    client: TestClient, scenario: Scenario, with_suggestion: bool, sent_letters,
) -> None:
    """Продавец заменил снимок и поправил название до отправки карточки."""
    describer = LocalDescriber()
    if with_suggestion:
        job = scenario.start(client)
        processing.process_job(
            uuid.UUID(job), get_describer=lambda key: describer, read_file=get_file_storage().read,
        )
        result = client.get(f"{scenario.path}/jobs/{job}").json()["result"]
        assert result["state"] == "ready"
        assert result["suggestion"]["name"] == "Настольная лампа"
    first = f"photos/{scenario.photo}/medium.webp"
    assert client.get(f"/account/media/{first}").status_code == 200
    assert client.get(f"/media/public/{first}").status_code == 404
    assert not query("SELECT id FROM products")
    assert not query("SELECT id FROM moderation_decisions")

    replacement = client.post(
        "/api/photos", files={"file": ("final.jpg", jpeg(600, 800), "image/jpeg")},
        headers={"X-CSRF-Token": scenario.csrf},
    )
    assert replacement.status_code == 201
    final = replacement.json()
    name = "Настольная лампа с прищепкой"
    product = product_id_from(add_product(
        client, str(scenario.point), photo_ids=[final["id"]], name=name,
    ))
    row, = query("SELECT id, moderation_status, moderation_requested_at FROM products")
    assert str(row["id"]) == product and row["moderation_status"] == "pending"
    assert not query("SELECT id FROM moderation_decisions")
    version = row["moderation_requested_at"].isoformat()
    public = f"/media/public/photos/{final['id']}/medium.webp"
    client.cookies.clear()
    sign_in_as(client, "admin", "review@example.com")
    assert client.get(f"/account/media/{first}").status_code == 404
    checked = client.get(final["medium_url"])
    assert checked.status_code == 200 and checked.content
    assert client.get(public).status_code == 404
    response = client.post(
        f"/account/moderation/products/{product}/approve",
        data={
            "csrf_token": csrf_token_from(client, "/account/moderation/products"),
            "requested_at": version,
        },
        follow_redirects=False,
    )
    assert response.status_code == 303
    content = approved_content("product", product, version)
    assert content["photos"] == [final["id"]]
    assert content["name"] == name
    assert client.get(final["medium_url"]).status_code == 404
    client.cookies.clear()
    assert client.get(public).status_code == 404
    deliver_outbox_events()
    assert client.get(public).content == checked.content
    assert client.get(f"/media/public/{first}").status_code == 404
    assert len(_jobs()) == len(describer.calls) == int(with_suggestion)


def test_pro_angles_are_ordered_and_charge_one_fill(
    client: TestClient, scenario: Scenario, monkeypatch: pytest.MonkeyPatch,
) -> None:
    photos = [new_photo_id(), scenario.photo, new_photo_id(), new_photo_id(), new_photo_id()]
    over = scenario.send_angles(client, photos[:2])
    assert over.status_code == 400
    assert over.json()["error"]["params"]["access"]["max_photos"] == 1
    use_pro(monkeypatch, scenario.seller)
    for invalid in (
        [scenario.photo, scenario.photo.upper()], [scenario.photo, insert_photo(None)],
        [scenario.photo, str(uuid.uuid4())], photos + [new_photo_id()],
    ):
        assert scenario.send_angles(client, invalid).status_code == 400
    assert not _jobs() and not _events()
    assert not query("SELECT * FROM product_assistance_project_usage")

    accepted = scenario.send_angles(client, photos)
    assert accepted.status_code == 202
    job = accepted.json()["job_id"]
    assert accepted.json()["access"]["max_photos"] == 5
    assert scenario.send_angles(client, photos).json()["job_id"] == job
    assert scenario.send_angles(client, photos[::-1]).status_code == 409
    assert _events() == [{"payload": {"job_id": job}}]
    assert _usage() == (0, 1, 0, 1, 0, 0, 0, 1)
    fake = LocalDescriber()
    processing.process_job(
        uuid.UUID(job), get_describer=lambda key: fake, read_file=lambda key, limit: key.encode(),
    )
    request, = fake.calls
    # Один новый снимок среди прежних. Внешнее чтение получает только старые ключи.
    assert request.photos == tuple(
        _medium_copy(photo) if photo == scenario.photo else f"photos/{photo}/medium.webp".encode()
        for photo in photos
    )
    assert _usage() == (1, 0, 1, 0, 0, 0, 1, 0)
    assert not query("SELECT * FROM product_assistance_job_photos")


@pytest.mark.parametrize("change", ["before_claim", "during_read", "missing_file"])
def test_no_partial_payment_when_one_angle_is_lost_or_limit_drops(
    client: TestClient, scenario: Scenario, change: str,
) -> None:
    # Та же возможность по условиям Free, без смены кода и назначения Pro.
    query("UPDATE product_assistance_policies SET max_photos=2")
    photos = [scenario.photo, new_photo_id()]
    job = scenario.send_angles(client, photos).json()["job_id"]
    reduce_limit = "UPDATE product_assistance_policies SET max_photos=1"
    if change == "before_claim":
        query(reduce_limit)
    reads = []
    fake = LocalDescriber()

    def read(key: str, limit: int) -> bytes:
        reads.append(key)
        if change == "during_read":
            query(reduce_limit)
        if change == "missing_file":
            return get_file_storage().read(key, limit)
        return b"photo"

    processing.process_job(uuid.UUID(job), get_describer=lambda key: fake, read_file=read)
    assert reads == ([] if change == "before_claim" else [f"photos/{photos[1]}/medium.webp"])
    assert not fake.calls and _jobs()[0]["state"] == "failed"
    assert _usage() == (0, 0, 0, 0, 0, 0, 0, 0)
    assert not query("SELECT * FROM product_assistance_job_photos")


def test_closed_build_rejects_open_tab_even_if_settings_are_enabled(
    client: TestClient, scenario: Scenario, monkeypatch: pytest.MonkeyPatch,
) -> None:
    job = scenario.start(client)
    monkeypatch.delitem(app.dependency_overrides, available_models)
    assert client.get(f"{scenario.path}/jobs/{job}").status_code == 404
    assert scenario.send(client, request_key=str(uuid.uuid4())).status_code == 403
    assert len(_jobs()) == len(_events()) == 1
    assert _usage() == (0, 1, 0, 1, 0, 0, 0, 1)
    subscriber.process_requested_job(job)
    assert _jobs()[0]["state"] == "failed"
    assert _usage() == (0, 0, 0, 0, 0, 0, 0, 0)


def test_rejects_malformed_unauthorized_and_stale_requests(
    client: TestClient, scenario: Scenario,
) -> None:
    path = scenario.path + "/suggestions"
    headers = {"X-CSRF-Token": scenario.csrf}
    assert client.post(path).status_code == 403
    assert client.post(
        path, headers={**headers, "Origin": "https://other.invalid"},
        files={key: (None, value) for key, value in scenario.fields().items()},
    ).status_code == 403
    assert client.post(path, headers=headers, data=scenario.fields()).status_code == 400
    for changes in (
        {"request_key": "invalid"}, {"settings_version": "1.5"}, {"photo_ids": ""},
        {"photo_ids": insert_photo(None)}, {"photo_ids": str(uuid.uuid4())},
        {"action_token": scenario.action + "!"},
        {"action_token": issue_assistance_action(uuid.uuid4(), scenario.point, datetime.now(UTC))},
        {"action_token": issue_assistance_action(
            scenario.seller, scenario.point, datetime.now(UTC) - timedelta(minutes=31)
        )},
    ):
        response = scenario.send(client, **changes)
        assert response.status_code == 400, changes.keys()
        assert set(response.json()["error"]) == {"code", "params", "request_id"}
    fields = [(k, (None, v)) for k, v in scenario.fields().items()]
    for extra in ("model", "tariff", "url", "transcript", "photo_ids", "recording"):
        response = client.post(path, files=fields + [(extra, (None, "sensitive"))], headers=headers)
        assert response.status_code == 400
        assert "sensitive" not in response.text
    response = client.post(path, files=fields + [("recording", ("a.wav", b"raw"))], headers=headers)
    assert response.status_code == 400
    assert scenario.send(client, photo_ids="x" * 17_000).status_code == 400
    stale = scenario.send(client, settings_version="2")
    assert stale.status_code == 409
    assert stale.json()["error"]["params"]["access"]["settings_version"] == 1
    query("UPDATE product_assistance_settings SET enabled=false")
    assert scenario.send(client).status_code == 403
    query("UPDATE users SET is_email_verified=false")
    assert client.post(path, headers=headers).status_code == 403
    assert not _jobs() and not _events()
    assert not query("SELECT * FROM product_assistance_project_usage")


@pytest.mark.parametrize("role", ["guest", "buyer", "admin", "blocked"])
def test_seller_endpoints_recheck_account_on_each_request(
    client: TestClient, scenario: Scenario, role: str,
) -> None:
    job = scenario.start(client)
    if role == "guest":
        client.cookies.clear()
    elif role == "blocked":
        query("UPDATE users SET status='blocked'")
    else:
        query("UPDATE users SET role=:role", role=role)
    for response in (
        scenario.send(client, request_key=str(uuid.uuid4())), client.get(f"{scenario.path}/jobs/{job}"),
    ):
        assert response.status_code in (401, 403)
        assert "error" in response.json()
    assert len(_jobs()) == len(_events()) == 1
    assert _usage() == (0, 1, 0, 1, 0, 0, 0, 1)


def test_same_daily_usage_after_upgrade_and_return_to_free(
    client: TestClient, scenario: Scenario, monkeypatch: pytest.MonkeyPatch,
) -> None:
    query("UPDATE product_assistance_policies SET daily_fill_limit=1 WHERE tariff='free'")
    fake = LocalDescriber()
    monkeypatch.setattr(subscriber, "get_describer", lambda key: fake)
    subscriber.process_requested_job(scenario.start(client))
    with monkeypatch.context() as tariff:
        use_pro(tariff, scenario.seller)
        upgraded = scenario.send(client, request_key=str(uuid.uuid4()))
        assert upgraded.status_code == 202
        assert upgraded.json()["access"]["remaining_fills"] == 0
        subscriber.process_requested_job(upgraded.json()["job_id"])
    assert scenario.send(client, request_key=str(uuid.uuid4())).status_code == 429
    assert _usage() == (2, 0, 2, 0, 0, 0, 2, 0)


def test_lost_broker_confirmation_redelivers_only_the_job_id(
    client: TestClient, scenario: Scenario, monkeypatch: pytest.MonkeyPatch, sent_letters,
) -> None:
    # Сначала доставляем события регистрации, дальше работает только имитатор брокера.
    deliver_outbox_events()
    job = scenario.start(client)
    queued = []

    class Broker:
        def apply_async(self, *, kwargs):
            queued.append(kwargs)
            if len(queued) == 1:
                raise ConnectionError("lost confirmation")

    routes = {ProductByPhotoEvent.JOB_REQUESTED: [Broker()]}
    with pytest.raises(ConnectionError):
        asyncio.run(relay_outbox_events(routes))
    assert _usage() == (0, 1, 0, 1, 0, 0, 0, 1)
    assert asyncio.run(relay_outbox_events(routes)) == 1
    assert asyncio.run(relay_outbox_events(routes)) == 0
    assert queued == [{"job_id": job}] * 2
    fake = LocalDescriber()
    monkeypatch.setattr(subscriber, "get_describer", lambda key: fake)
    for message in queued:
        subscriber.process_requested_job(**message)
    assert len(fake.calls) == 1
    assert _usage() == (1, 0, 1, 0, 0, 0, 1, 0)


@pytest.mark.parametrize("limit", ["fills", "descriptions", "seller"])
def test_two_sessions_cannot_take_the_last_unit_twice(scenario: Scenario, limit: str) -> None:
    if limit == "seller":
        query("UPDATE product_assistance_policies SET daily_fill_limit=1")
    elif limit == "fills":
        query("UPDATE product_assistance_settings SET fills=1")
    else:
        query("UPDATE product_assistance_settings SET descriptions=1")

    async def race() -> None:
        barrier = asyncio.Barrier(2)

        async def submit(key: uuid.UUID):
            async with worker_session() as session:
                async def read():
                    assert not session.in_transaction()
                    await barrier.wait()
                    return SuggestionSubmission(key, 1, (scenario.photo,), None)

                try:
                    return await request_product_suggestion(
                        session, scenario.seller, scenario.point, read, available=app.dependency_overrides[available_models](),
                    )
                except DailyLimitReached as error:
                    assert error.params["retry_after_seconds"] > 0
                    return None

        # Сначала две одинаковые отправки в первый момент периода, затем два разных ключа.
        key = uuid.uuid4()
        first, repeat = await asyncio.wait_for(asyncio.gather(submit(key), submit(key)), 10)
        assert first == repeat and first.access.remaining_fills == 0
        async with worker_session() as session:
            assert await expire_jobs(session, datetime.now(UTC) + timedelta(minutes=6)) == 1
        replies = await asyncio.wait_for(asyncio.gather(submit(uuid.uuid4()), submit(uuid.uuid4())), 10)
        assert replies.count(None) == 1

    asyncio.run(race())
    assert len(_jobs()) == len(_events()) == 2
    assert _usage() == (0, 1, 0, 1, 0, 0, 0, 1)


def test_claim_paid_marker_late_completion_and_expiration(
    client: TestClient, scenario: Scenario,
) -> None:
    job_id = uuid.UUID(scenario.start(client))

    async def run() -> None:
        claims = await asyncio.gather(
            processing.claim_materials(job_id), processing.claim_materials(job_id)
        )
        assert claims.count(None) == 1
        attempt = next(claim.attempt for claim in claims if claim)
        starts = await asyncio.gather(
            processing.start_paid_step(attempt, PaidStep.DESCRIPTION),
            processing.start_paid_step(attempt, PaidStep.DESCRIPTION),
        )
        assert sorted(starts) == [False, True]
        async with worker_session() as session:
            assert await expire_jobs(session, attempt.lease_until) == 1
            assert await expire_jobs(session, attempt.lease_until) == 0
        await processing.complete_attempt(
            attempt, JobResult(JobState.READY, ProductSuggestion("Лампа", None, None), None)
        )

    asyncio.run(run())
    assert _usage() == (0, 0, 1, 0, 0, 0, 0, 0)
    assert not query("SELECT * FROM product_assistance_job_photos")
    assert _jobs()[0]["state"] == "expired" and _jobs()[0]["name"] is None
    assert scenario.send(client).status_code == 404
    assert client.get(f"{scenario.path}/jobs/{job_id}").status_code == 404
    assert len(_events()) == 1
    query("UPDATE product_assistance_jobs SET expires_at=now()")
    worker.clean_up_assistance_jobs()
    assert not _jobs()
    assert _usage() == (0, 0, 1, 0, 0, 0, 0, 0)


@pytest.mark.parametrize("failure", ["timeout", "no_fields", "missing_file", "provider_off"])
def test_failed_job_releases_personal_fill_and_counts_only_started_calls(
    client: TestClient, scenario: Scenario, failure: str, caplog: pytest.LogCaptureFixture,
) -> None:
    job_id = scenario.start(client)

    class FailingDescriber(LocalDescriber):
        def suggest(self, request: DescriptionRequest) -> DescriptionResult:
            self.calls.append(request)
            if failure == "timeout":
                raise TimeoutError("private response")
            return DescriptionResult(MaterialStatus.CLEAR, (), ProductSuggestion(None, uuid.uuid4(), "too short"))

    fake = FailingDescriber()
    if failure == "missing_file":
        query("DELETE FROM temporary_photo_files WHERE size='medium'")
        get_file_storage().save(f"photos/{scenario.photo}/medium.webp", b"unrelated", "image/webp")
    if failure == "provider_off":
        subscriber.process_requested_job(job_id)
    else:
        processing.process_job(
            uuid.UUID(job_id), get_describer=lambda key: fake,
            read_file=get_file_storage().read,
        )
    subscriber.process_requested_job(job_id)
    charged = int(failure in ("timeout", "no_fields"))
    assert len(fake.calls) == charged
    response = client.get(f"{scenario.path}/jobs/{job_id}")
    assert response.json()["result"]["state"] == "failed"
    assert response.json()["result"]["suggestion"] is None
    assert "private response" not in response.text and "private response" not in caplog.text
    assert response.json()["access"]["remaining_fills"] == 2
    assert _usage() == (0, 0, charged, 0, 0, 0, 0, 0)
    assert not query("SELECT * FROM product_assistance_job_photos")


@pytest.mark.parametrize("change", ["disabled", "blocked", "point_deleted", "email", "photo", "city"])
def test_changes_during_file_read_stop_payment(
    client: TestClient, scenario: Scenario, change: str,
) -> None:
    # Сетевое ожидание осталось только у фото из прежнего хранилища.
    scenario = replace(scenario, photo=new_photo_id())
    job_id = scenario.start(client)
    fake = LocalDescriber()
    observed = []

    def read(key: str, limit: int) -> bytes:
        observed.append(key)
        _assert_no_open_transaction()
        query({
            "disabled": "UPDATE product_assistance_settings SET enabled=false",
            "blocked": "UPDATE users SET status='blocked'",
            "point_deleted": "DELETE FROM trade_points",
            "email": "UPDATE users SET is_email_verified=false",
            "photo": "UPDATE photos SET uploaded_by=NULL",
            "city": "UPDATE cities SET stage='soon'",
        }[change])
        return b"photo"

    processing.process_job(uuid.UUID(job_id), get_describer=lambda key: fake, read_file=read)
    assert observed == [f"photos/{scenario.photo}/medium.webp"]
    assert not fake.calls and _jobs()[0]["state"] == "failed"
    assert _usage() == (0, 0, 0, 0, 0, 0, 0, 0)
    assert not query("SELECT * FROM product_assistance_job_photos")
    if change in ("point_deleted", "city", "email"):
        assert client.get(f"{scenario.path}/jobs/{job_id}").status_code == 404


def test_point_deletion_during_acceptance_is_a_domain_error(scenario: Scenario) -> None:
    """Удаление выиграло гонку. Запрос должен дождаться его до создания резерва."""
    async def race() -> None:
        async with asyncio.timeout(10), worker_session() as deleting, worker_session() as submitting:
            await find_seller_trade_point(deleting, scenario.seller, scenario.point, for_update=True)

            async def read() -> SuggestionSubmission:
                return SuggestionSubmission(uuid.uuid4(), 1, (scenario.photo,), None)

            task = asyncio.create_task(
                request_product_suggestion(
                    submitting, scenario.seller, scenario.point, read, available=app.dependency_overrides[available_models](),
                )
            )
            await wait_until_blocked(deleting, task)
            assert await delete_seller_trade_point(deleting, scenario.seller, scenario.point)
            with pytest.raises(TradePointNotFound):
                await task

    asyncio.run(race())
    assert not _jobs() and not _events()
    assert not query("SELECT 1 FROM product_assistance_project_usage")


def test_point_deletion_waits_for_accepted_job(scenario: Scenario) -> None:
    """Приём первым занял точку. После удаления задание освобождает резерв без вызова ИИ."""
    async def race() -> uuid.UUID:
        async with asyncio.timeout(10), worker_session() as submitting, worker_session() as deleting:
            await ensure_job_owner(submitting, scenario.seller, scenario.point, for_insert=True)
            task = asyncio.create_task(delete_seller_trade_point(deleting, scenario.seller, scenario.point))
            await wait_until_blocked(submitting, task)
            settings = await find_job_settings(submitting, voice_available=False, for_action=True)
            job = await jobs.create_job(
                submitting, seller_id=scenario.seller, trade_point_id=scenario.point,
                request_key=uuid.UUID(scenario.key), photo_ids=(uuid.UUID(scenario.photo),),
                settings_version=settings.version, settings=settings, now=datetime.now(UTC),
                available=app.dependency_overrides[available_models](),
            )
            await submitting.commit()
            assert await task
            return job.id

    job_id = asyncio.run(race())
    assert _events() == [{"payload": {"job_id": str(job_id)}}]
    assert _usage() == (0, 1, 0, 1, 0, 0, 0, 1)
    fake = LocalDescriber()
    processing.process_job(job_id, get_describer=lambda key: fake, read_file=get_file_storage().read)
    assert not fake.calls and _jobs()[0]["state"] == "failed"
    assert _usage() == (0, 0, 0, 0, 0, 0, 0, 0)


def test_point_disappears_during_paid_description(client: TestClient, scenario: Scenario) -> None:
    """Сохранить технический расход. Удалённая точка больше не может получить результат."""
    job = scenario.start(client)

    class DeletingDescriber(LocalDescriber):
        def suggest(self, request: DescriptionRequest) -> DescriptionResult:
            async def remove() -> None:
                async with worker_session() as session:
                    assert await delete_seller_trade_point(session, scenario.seller, scenario.point)

            asyncio.run(remove())
            return super().suggest(request)

    fake = DeletingDescriber()
    for _ in range(2):
        processing.process_job(
            uuid.UUID(job), get_describer=lambda key: fake, read_file=get_file_storage().read
        )
    row, = _jobs()
    assert row["trade_point_id"] is None and row["state"] == "failed"
    assert row["name"] is row["category_id"] is row["description"] is None
    assert client.get(f"{scenario.path}/jobs/{job}").status_code == 404
    assert not query("SELECT 1 FROM product_assistance_job_photos")
    assert len(fake.calls) == 1 and _usage() == (0, 0, 1, 0, 0, 0, 0, 0)
    query("UPDATE product_assistance_jobs SET expires_at=now()")
    worker.clean_up_assistance_jobs()
    assert not _jobs() and _usage() == (0, 0, 1, 0, 0, 0, 0, 0)


def test_quota_and_ip_limits_have_retry_after(
    client: TestClient, scenario: Scenario, monkeypatch: pytest.MonkeyPatch,
) -> None:
    query("UPDATE product_assistance_settings SET descriptions=1")
    job_id = scenario.start(client)
    assert scenario.start(client) == job_id
    limited = scenario.send(client, request_key=str(uuid.uuid4()))
    assert limited.status_code == 429 and int(limited.headers["retry-after"]) > 0
    assert limited.json()["error"]["params"]["access"]["remaining_fills"] == 0
    for api, name in ((submit_api, "SUGGESTIONS_PER_IP"), (read_api, "JOB_READS_PER_IP")):
        monkeypatch.setattr(api, name, InMemoryRateLimiter(max_attempts=0, window_seconds=60))
    for response in (scenario.send(client), client.get(f"{scenario.path}/jobs/{job_id}")):
        assert response.status_code == 429 and int(response.headers["retry-after"]) > 0
    assert len(_events()) == 1


def _assert_no_open_transaction() -> None:
    assert not query(
        "SELECT pid FROM pg_stat_activity WHERE datname=current_database() AND pid<>pg_backend_pid() "
        "AND state LIKE 'idle in transaction%'"
    )


def test_stale_worker_does_not_hold_a_database_connection_or_send_again(
    client: TestClient, scenario: Scenario,
) -> None:
    job_id = uuid.UUID(scenario.start(client))
    during_call = []

    class StrictDescriber(LocalDescriber):
        def suggest(self, request: DescriptionRequest) -> DescriptionResult:
            _assert_no_open_transaction()
            assert _jobs()[0]["description_started"] is True
            assert _usage() == (0, 1, 0, 1, 0, 0, 0, 1)
            # Пока сеть занята, та же доставка и уборка не ждут транзакцию вызова.
            assert asyncio.run(processing.claim_materials(job_id)) is None
            query("UPDATE product_assistance_jobs SET expires_at=now()")
            worker.clean_up_assistance_jobs()
            during_call.append(_jobs()[0]["state"])
            return super().suggest(request)

    fake = StrictDescriber()
    processing.process_job(job_id, get_describer=lambda key: fake, read_file=get_file_storage().read)
    assert during_call == ["expired"]
    assert _jobs()[0]["name"] is None
    assert _usage() == (0, 0, 1, 0, 0, 0, 0, 0)


def test_lost_access_and_unknown_job_are_indistinguishable(
    client: TestClient, scenario: Scenario,
) -> None:
    job_id = scenario.start(client)
    path = f"{scenario.path}/jobs/{job_id}"
    client.cookies.clear()
    assert client.get(path, follow_redirects=False).status_code in (401, 403)
    other = seller_with_approved_trade_point(client, "other@example.com")
    other_path = f"/api/points/{other}/product-by-photo/jobs"
    for url in (path, f"{other_path}/{job_id}", f"{other_path}/{uuid.uuid4()}", f"{other_path}/bad"):
        response = client.get(url)
        assert response.status_code == 404
        assert response.headers["cache-control"] == "private, no-store"
        assert response.json()["error"]["code"] == "PRODUCT_BY_PHOTO_JOB_UNAVAILABLE"
        assert not response.json()["error"]["params"]
    assert len(_events()) == 1


def test_photo_cleanup_respects_the_job_until_failure(
    client: TestClient, scenario: Scenario,
) -> None:
    job_id = scenario.start(client)
    query("UPDATE photos SET unused_since=now() - interval '20 days'")
    worker.clean_up_photos()
    photo = _medium_copy(scenario.photo)
    assert photo
    assert not query("SELECT id FROM photos WHERE unused_since IS NOT NULL")
    # Ссылка задания нужна уборке, но сама по себе не допускает к просмотру.
    client.cookies.clear()
    sign_in_as(client, "admin", "review@example.com")
    assert client.get(f"/account/media/photos/{scenario.photo}/medium.webp").status_code == 404
    assert client.get(f"/media/public/photos/{scenario.photo}/medium.webp").status_code == 404
    query("UPDATE product_assistance_policies SET photo_allowed=false")
    subscriber.process_requested_job(job_id)
    assert _jobs()[0]["state"] == "failed"
    assert _usage() == (0, 0, 0, 0, 0, 0, 0, 0)
    assert _medium_copy(scenario.photo) == photo
    worker.clean_up_photos()
    assert query("SELECT id FROM photos WHERE unused_since IS NOT NULL") == [
        {"id": uuid.UUID(scenario.photo)}
    ]


def test_expired_result_cannot_be_read_before_cleanup(client: TestClient, scenario: Scenario) -> None:
    job_id = scenario.start(client)
    processing.process_job(
        uuid.UUID(job_id), get_describer=lambda key: LocalDescriber(), read_file=get_file_storage().read
    )
    assert _jobs()[0]["state"] == "ready"
    query("UPDATE product_assistance_jobs SET expires_at=now()")
    assert client.get(f"{scenario.path}/jobs/{job_id}").status_code == 404
    assert scenario.send(client).status_code == 404
    worker.clean_up_assistance_jobs()
    assert not _jobs()
    assert _usage() == (1, 0, 1, 0, 0, 0, 1, 0)


def test_no_partial_reservation_when_event_fails(
    client: TestClient, scenario: Scenario, monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fail(*args):
        raise RuntimeError("test outbox failure")

    monkeypatch.setattr(jobs, "add_event", fail)
    with pytest.raises(RuntimeError, match="test outbox failure"):
        scenario.send(client)
    assert not _events() and not _jobs()
    assert not query("SELECT * FROM product_assistance_project_usage")
    assert not query("SELECT * FROM product_assistance_seller_usage")
    assert not query("SELECT * FROM product_assistance_job_photos")


def test_job_settles_against_its_original_day(scenario: Scenario) -> None:
    before_reset = datetime(2026, 12, 16, 20, 59, tzinfo=UTC)

    async def run() -> None:
        async with worker_session() as session:
            async def submit():
                return SuggestionSubmission(uuid.uuid4(), 1, (scenario.photo,), None)

            accepted = await request_product_suggestion(
                session, scenario.seller, scenario.point, submit, before_reset,
                available=app.dependency_overrides[available_models](),
            )
            after_reset = before_reset + timedelta(seconds=65)
            attempt, _, _ = await jobs.claim_job(session, accepted.job_id, after_reset)
            await session.commit()
            assert await jobs.begin_step(session, attempt, PaidStep.DESCRIPTION, after_reset)
            await session.commit()
            result = JobResult(JobState.READY, ProductSuggestion("Лампа", None, None), None)
            await jobs.finish_job(session, attempt, result, after_reset)
            await session.commit()

    asyncio.run(run())
    assert _usage() == (1, 0, 1, 0, 0, 0, 1, 0)
    assert query("SELECT period_start FROM product_assistance_project_usage")[0]["period_start"] == (
        datetime(2026, 12, 15, 21, tzinfo=UTC)
    )
