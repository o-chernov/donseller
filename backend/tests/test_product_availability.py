"""Сбой модели, резерв и общая пауза. Исполнители целиком локальные."""

import asyncio
import uuid
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
from conftest import query
from fastapi.testclient import TestClient
from test_product_assistance_jobs import LocalDescriber, Scenario, prepare_scenario

from app.core.ai_models import PROVIDER_LABELS, Provider
from app.core.database import worker_session
from app.core.file_storage import get_file_storage
from app.main import app
from app.modules.product_by_photo.dependencies import available_models, get_describer
from app.modules.product_by_photo.domain.availability import Health, Route, reserve_route
from app.modules.product_by_photo.domain.errors import FailureKind, ProviderUnavailable, SuggestionUnavailable
from app.modules.product_by_photo.domain.product_describer import DescriptionRequest, DescriptionResult
from app.modules.product_by_photo.domain.settings import DescriptionModelKey, FailurePolicy, find_settings
from app.modules.product_by_photo.features.process_job.service import process_job

FLASH = DescriptionModelKey.YANDEX_FLASH
GLM = DescriptionModelKey.YANDEX_GLM
READY = replace(available_models(), ready=frozenset({FLASH, GLM}))


def test_profiles_have_explicit_recipients() -> None:
    assert set(PROVIDER_LABELS) == set(Provider)
    for model in available_models().descriptions:
        assert model.provider.label
        if model.speech.recipient is not None:
            assert model.speech.recipient == model.provider


def test_sliding_window_success_single_probe_and_expired_lease() -> None:
    policy = FailurePolicy(3, 10, 25)
    state = Health(scope="model:test", failures=[])
    now = datetime.now(UTC)
    job = uuid.uuid4()
    for seconds in (0, 9, 12):
        state.report(job, now + timedelta(seconds=seconds), policy, ProviderUnavailable())
    assert state.retry_at is None
    state.report(job, now + timedelta(seconds=13), policy, None)
    for seconds in (14, 15):
        state.report(job, now + timedelta(seconds=seconds), policy, ProviderUnavailable())
    assert state.retry_at is None
    state.report(job, now + timedelta(seconds=16), policy, ProviderUnavailable())
    assert state.retry_at == now + timedelta(seconds=41)
    state.report(job, now + timedelta(seconds=17), policy, None)
    assert not state.accepts(now + timedelta(seconds=40))
    assert state.accepts(now + timedelta(seconds=41))
    state.probe_job_id = uuid.uuid4()
    state.probe_until = now + timedelta(seconds=50)
    assert not state.accepts(now + timedelta(seconds=42))
    assert state.accepts(now + timedelta(seconds=50))
    state.report(state.probe_job_id, now + timedelta(seconds=51), policy, None)
    assert state.retry_at is not None
    state.probe_job_id = job
    state.probe_until = now + timedelta(seconds=60)
    state.report(job, now + timedelta(seconds=52), policy, ProviderUnavailable())
    assert state.retry_at == now + timedelta(seconds=77)


@pytest.fixture
def seller(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> Scenario:
    monkeypatch.setitem(app.dependency_overrides, available_models, lambda: READY)
    scenario = prepare_scenario(client)
    query(
        "UPDATE product_assistance_settings SET provider='yandex_ai_studio', model='yandex_flash', "
        "fallback_model='yandex_glm', failure_threshold=1, pause_seconds=180"
    )
    return scenario


def _process(job: str, calls: list[Route], failure: Exception | None = None) -> None:
    class Fake(LocalDescriber):
        def __init__(self, selected: Route) -> None:
            super().__init__()
            self.route = selected

        def suggest(self, request: DescriptionRequest) -> DescriptionResult:
            calls.append(self.route)
            if failure:
                raise failure
            return super().suggest(request)

    process_job(uuid.UUID(job), get_describer=Fake, read_file=get_file_storage().read)


def test_one_fallback_call_only_for_next_action(client: TestClient, seller: Scenario) -> None:
    calls: list[Route] = []
    first = seller.start(client)
    _process(first, calls, ProviderUnavailable())
    assert seller.start(client) == first
    _process(first, calls)
    assert [r.model for r in calls] == [FLASH]
    second = replace(seller, key=str(uuid.uuid4())).start(client)
    query("UPDATE product_assistance_settings SET fallback_model=NULL, version=2")
    _process(second, calls)
    assert [r.model for r in calls] == [FLASH, GLM]
    assert query("SELECT model, state FROM product_assistance_jobs ORDER BY created_at") == [
        {"model": "yandex_flash", "state": "failed"}, {"model": "yandex_glm", "state": "ready"},
    ]
    assert query("SELECT used, reserved FROM product_assistance_seller_usage") == [{"used": 1, "reserved": 0}]


def test_both_paused_no_new_reservation_and_form_stays(client: TestClient, seller: Scenario) -> None:
    calls: list[Route] = []
    for _ in range(2):
        job = replace(seller, key=str(uuid.uuid4())).start(client)
        _process(job, calls, ProviderUnavailable())
    page = client.get(f"/account/points/{seller.point}/products/new")
    assert "data-photo-paused" in page.text and 'name="price"' in page.text
    assert seller.send(client).status_code == 403
    assert [r.model for r in calls] == [FLASH, GLM]
    assert query("SELECT used, reserved FROM product_assistance_seller_usage") == [{"used": 0, "reserved": 0}]
    assert query("SELECT descriptions_used, descriptions_reserved FROM product_assistance_project_usage") == [
        {"descriptions_used": 2, "descriptions_reserved": 0}
    ]


def test_shared_quota_stops_queued_job_and_respects_retry_after(client: TestClient, seller: Scenario) -> None:
    calls: list[Route] = []
    first = seller.start(client)
    second = replace(seller, key=str(uuid.uuid4())).start(client)
    before = datetime.now(UTC)
    _process(first, calls, ProviderUnavailable(FailureKind.QUOTA, 300))
    _process(second, calls)
    state, = query("SELECT * FROM product_assistance_health WHERE retry_at IS NOT NULL")
    assert state["scope"] == "provider:yandex_ai_studio"
    assert state["retry_at"] >= before + timedelta(seconds=300)
    assert [r.model for r in calls] == [FLASH]
    assert seller.start(client) == first
    assert replace(seller, key=str(uuid.uuid4())).send(client).status_code == 403
    assert query("SELECT used, reserved FROM product_assistance_seller_usage") == [{"used": 0, "reserved": 0}]


def test_recovery_is_a_new_action_and_restores_primary(client: TestClient, seller: Scenario) -> None:
    calls: list[Route] = []
    _process(seller.start(client), calls, ProviderUnavailable())
    query("UPDATE product_assistance_health SET retry_at=now() WHERE reason IS NOT NULL")
    probe = replace(seller, key=str(uuid.uuid4())).start(client)
    _process(probe, calls)
    assert not query("SELECT scope FROM product_assistance_health WHERE retry_at IS NOT NULL")
    _process(replace(seller, key=str(uuid.uuid4())).start(client), calls)
    assert [r.model for r in calls] == [FLASH, FLASH, FLASH]


def test_revoking_local_access_does_not_change_queued_recipient(client: TestClient, seller: Scenario) -> None:
    job = seller.start(client)
    # У воркера нет разрешённых ключей. Доступ сайта имитирует только зависимость FastAPI.
    process_job(uuid.UUID(job), get_describer=get_describer, read_file=get_file_storage().read)
    assert query("SELECT model, state, description_started FROM product_assistance_jobs") == [
        {"model": "yandex_flash", "state": "failed", "description_started": False}
    ]
    assert query("SELECT used, reserved FROM product_assistance_seller_usage") == [{"used": 0, "reserved": 0}]


def test_content_refusal_does_not_switch_models(client: TestClient, seller: Scenario) -> None:
    calls: list[Route] = []
    _process(seller.start(client), calls, SuggestionUnavailable())
    _process(replace(seller, key=str(uuid.uuid4())).start(client), calls)
    assert [r.model for r in calls] == [FLASH, FLASH]


def test_two_sessions_get_one_probe_and_one_fallback(client: TestClient, seller: Scenario) -> None:
    _process(seller.start(client), [], ProviderUnavailable())
    query("UPDATE product_assistance_health SET retry_at=now() WHERE reason IS NOT NULL")

    async def run() -> None:
        async def submit() -> Route:
            async with worker_session() as session:
                now = datetime.now(UTC)
                selected = await reserve_route(
                    session, await find_settings(session), READY, now, uuid.uuid4(),
                    now + timedelta(minutes=5), with_voice=False, photos=1,
                )
                await session.commit()
                return selected

        results = await asyncio.gather(submit(), submit())
        assert {item.model for item in results} == {FLASH, GLM}

    asyncio.run(run())
