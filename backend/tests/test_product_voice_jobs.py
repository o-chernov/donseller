"""Диктовка без снимков и с выбранными ракурсами. Исполнители работают без сети."""

import asyncio
import logging
import uuid
from dataclasses import replace

import pytest
from assistance_tariff import use_pro
from conftest import add_product, deliver_outbox_events, insert_photo, new_photo_id, query
from fastapi.testclient import TestClient
from sqlalchemy.exc import IntegrityError
from test_product_assistance_jobs import (
    Scenario,
    _assert_no_open_transaction,
    _events,
    _jobs,
    _medium_copy,
    _usage,
    prepare_scenario,
)
from voice_files import append_chunk, wav

from app import worker
from app.core.database import engine, worker_session
from app.core.settings import settings
from app.main import app
from app.modules.product_by_photo import dependencies
from app.modules.product_by_photo.dependencies import available_models
from app.modules.product_by_photo.domain.errors import (
    AssistanceUnavailable,
    InvalidMaterials,
    PhotoRisk,
    ProviderUnavailable,
    SpeechUnclear,
    SuggestionUnavailable,
    VoiceRisk,
)
from app.modules.product_by_photo.domain.inputs import prepare_recording
from app.modules.product_by_photo.domain.job_recording import JobRecording, store_recording
from app.modules.product_by_photo.domain.product_describer import (
    DescriptionRequest,
    DescriptionResult,
    MaterialStatus,
    ProductDescriber,
    ProductSuggestion,
)
from app.modules.product_by_photo.domain.settings import DescriptionModelKey
from app.modules.product_by_photo.domain.speech_transcriber import (
    SpeechTranscriber,
    SpokenDetails,
    VoiceRecording,
)
from app.modules.product_by_photo.domain.usage import PaidStep
from app.modules.product_by_photo.features.process_job import service as processing
from app.modules.product_by_photo.subscribers import process_requested_job as subscriber

SPOKEN = "Это небольшая лампа для работы за столом"


@pytest.fixture
def voice(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> Scenario:
    scenario = prepare_scenario(client)
    ready = replace(available_models(), ready=frozenset({DescriptionModelKey.PRIMARY}), transcription_available=True)
    monkeypatch.setitem(app.dependency_overrides, available_models, lambda: ready)
    query("UPDATE product_assistance_settings SET transcriptions=1")
    query("UPDATE product_assistance_policies SET voice_allowed=true")
    return scenario


def _send(
    client: TestClient, case: Scenario, data: bytes, *, photos: tuple[str, ...] = (), twice: bool = False,
):
    fields = case.fields()
    del fields["photo_ids"]
    parts = [(key, (None, value)) for key, value in fields.items()]
    parts.extend(("photo_ids", (None, photo)) for photo in photos)
    file = ("recording", ("unused-name.wav", data, "audio/wav"))
    return client.post(
        case.path + "/suggestions", headers={"X-CSRF-Token": case.csrf},
        files=parts + [file] * (2 if twice else 1),
    )


def _recordings() -> list:
    return query("SELECT content, duration_ms FROM product_assistance_job_recordings")


def test_recording_is_hidden_in_sql_error_and_logs(caplog: pytest.LogCaptureFixture) -> None:
    marker = b"DEMOAUDIOTESTS"
    raw = wav()
    recording = prepare_recording(raw[:44] + marker + raw[44 + len(marker):])
    assert marker in recording.content
    assert engine.sync_engine.hide_parameters

    async def fail_insert() -> None:
        async with worker_session() as session:
            store_recording(session, JobRecording(uuid.uuid4(), recording))
            with pytest.raises(IntegrityError) as failure:
                await session.flush()
            assert failure.value.orig.sqlstate == "23503"
            message = str(failure.value)
            assert "RIFF" not in message and marker.decode() not in message
            logging.getLogger(__name__).error("Тестовая запись %s", "demo-request", exc_info=failure.value)

    asyncio.run(fail_insert())
    assert "demo-request" in caplog.text and "IntegrityError" in caplog.text
    assert "RIFF" not in caplog.text and marker.decode() not in caplog.text


def test_only_permitted_audio_is_accepted(client: TestClient, voice: Scenario) -> None:
    assert _send(client, voice, b"not audio").status_code == 400
    assert _send(client, voice, wav(frames=480001)).status_code == 400
    assert _send(client, voice, wav(), twice=True).status_code == 400
    query("UPDATE product_assistance_policies SET max_photos_with_voice=0")
    assert _send(client, voice, wav(), photos=(voice.photo,)).status_code == 400
    silence = _send(client, voice, wav(silence=True))
    assert silence.status_code == 400 and SpeechUnclear.code in silence.text
    query("UPDATE product_assistance_policies SET voice_allowed=false")
    assert _send(client, voice, wav()).status_code == 403
    assert _send(client, voice, wav(), photos=(voice.photo,)).status_code == 403
    assert not _recordings() and not _events() and not _jobs()
    assert not query("SELECT * FROM product_assistance_project_usage")


def test_open_photo_risk_blocks_joint_request_before_storing_voice(client, voice, monkeypatch) -> None:
    use_pro(monkeypatch, voice.seller)
    query("UPDATE photos SET review_requested_at=now() WHERE id=:id", id=uuid.UUID(voice.photo))
    response = _send(client, voice, wav(), photos=(new_photo_id(), voice.photo))
    assert response.status_code == 422
    error = response.json()["error"]
    assert error["code"] == PhotoRisk.code and error["params"] == {"photo_index": 2}
    assert not _recordings() and not _events() and not _jobs()
    assert not query("SELECT * FROM product_assistance_project_usage")
    assert _send(client, voice, wav()).status_code == 202


@pytest.mark.parametrize("count", [0, 1, 2, 5])
def test_joint_request_preserves_order_and_charges_one_fill(
    client: TestClient, voice: Scenario, monkeypatch: pytest.MonkeyPatch, count: int,
) -> None:
    use_pro(monkeypatch, voice.seller)
    if count == 5:
        query("UPDATE product_assistance_policies SET max_photos_with_voice=5 WHERE tariff='pro'")
    # Выключение режима без диктовки не должно отключить сами вложения.
    query("UPDATE product_assistance_policies SET photo_allowed=false")
    assert voice.send(client).status_code == 403
    photos = tuple(new_photo_id() for _ in range(count))
    accepted = _send(client, voice, wav(), photos=photos)
    assert accepted.status_code == 202, accepted.text
    receipt = accepted.json()
    job = receipt["job_id"]
    assert receipt["access"]["max_photos_with_voice"] == (5 if count == 5 else 2)
    assert receipt["access"]["max_photos"] == 0
    assert _send(client, voice, wav(), photos=photos).json() == receipt
    if count:
        assert _send(client, voice, wav(), photos=photos[1:]).status_code == 409
    if count > 1:
        assert _send(client, voice, wav(), photos=photos[::-1]).status_code == 409
    assert _events() == [{"payload": {"job_id": job}}]
    assert _usage() == (0, 1, 0, 1, 0, 1, 0, 1)
    calls = []

    class Speech(SpeechTranscriber):
        def transcribe(self, recording: VoiceRecording) -> SpokenDetails:
            calls.append("speech")
            return SpokenDetails(SPOKEN)

    class Description(ProductDescriber):
        def suggest(self, request: DescriptionRequest) -> DescriptionResult:
            assert request.details == SpokenDetails(SPOKEN) and not _recordings()
            assert request.photos == tuple(f"photos/{photo}/medium.webp".encode() for photo in photos)
            calls.append("description")
            return DescriptionResult(MaterialStatus.CLEAR, (), ProductSuggestion("Лампа настольная", None, None))

    for _ in range(2):
        processing.process_job(
            uuid.UUID(job), get_describer=lambda key: Description(), get_transcriber=lambda route: Speech(),
            read_file=lambda key, limit: key.encode(),
        )
    assert calls == ["speech", "description"]
    assert _jobs()[0]["state"] == "ready" and _usage() == (1, 0, 1, 0, 1, 0, 1, 0)
    assert not query("SELECT * FROM product_assistance_job_photos") and not _recordings()
    assert not query("SELECT id FROM products")
    assert not query("SELECT id FROM moderation_decisions")
    if not photos:
        # Успешная диктовка без вложений не снимает требование к самой заявке.
        response = add_product(client, str(voice.point), name="Лампа настольная", photo_ids=[])
        assert response.status_code == 400
        assert "Добавьте хотя бы одно фото" in response.text
        assert not query("SELECT id FROM products")


def test_invalid_voice_attachments_create_no_reservation(
    client: TestClient, voice: Scenario, monkeypatch: pytest.MonkeyPatch,
) -> None:
    use_pro(monkeypatch, voice.seller)
    for photos in (
        (voice.photo, new_photo_id(), new_photo_id()), (voice.photo, voice.photo.upper()),
        (voice.photo, insert_photo(None)), (str(uuid.uuid4()),), ("not-an-id",),
    ):
        response = _send(client, voice, wav(), photos=photos)
        assert response.status_code == 400
    assert not _jobs() and not _events() and not _recordings()
    assert not query("SELECT * FROM product_assistance_project_usage")


@pytest.mark.parametrize("case, code", [
    ("limit_before", InvalidMaterials.code), ("limit_after", InvalidMaterials.code),
    ("unclear", SpeechUnclear.code), ("conflict", SuggestionUnavailable.code),
])
def test_joint_request_never_falls_back_to_one_source(
    client: TestClient, voice: Scenario, case: str, code: str,
) -> None:
    # У Free голос и одно вложение разрешены настройками тестового тарифа.
    job = _send(client, voice, wav(), photos=(voice.photo,)).json()["job_id"]
    medium = _medium_copy(voice.photo)
    lower = "UPDATE product_assistance_policies SET max_photos_with_voice=0"
    if case == "limit_before":
        query(lower)
    calls = []

    class Speech(SpeechTranscriber):
        def transcribe(self, recording: VoiceRecording) -> SpokenDetails:
            calls.append("speech")
            if case == "unclear":
                raise SpeechUnclear()
            if case == "limit_after":
                query(lower)
            return SpokenDetails("Я продаю чайник")

    class Description(ProductDescriber):
        def suggest(self, request: DescriptionRequest) -> DescriptionResult:
            calls.append("description")
            assert request.photos == (medium,) and request.details.text == "Я продаю чайник"
            return DescriptionResult(MaterialStatus.CLEAR, (), ProductSuggestion(None, None, None))

    processing.process_job(
        uuid.UUID(job), get_describer=lambda key: Description(), get_transcriber=lambda route: Speech(),
        read_file=lambda *args: pytest.fail("Временная копия уже прочитана из БД"),
    )
    assert calls == (["speech"] if case != "limit_before" else []) + (["description"] if case == "conflict" else [])
    assert _jobs()[0]["error_code"] == code
    assert _usage() == (0, 0, int(case == "conflict"), 0, int(case != "limit_before"), 0, 0, 0)
    assert not query("SELECT * FROM product_assistance_job_photos") and not _recordings()


@pytest.mark.parametrize("with_photo", [False, True])
def test_sensitive_dictation_stops_before_description(
    client: TestClient, voice: Scenario, monkeypatch: pytest.MonkeyPatch, caplog, with_photo: bool,
) -> None:
    use_pro(monkeypatch, voice.seller)
    secret = "Звоните +7 900 000 00 01"
    job = _send(client, voice, wav(), photos=(voice.photo,) if with_photo else ()).json()["job_id"]

    class Speech(SpeechTranscriber):
        def transcribe(self, recording: VoiceRecording) -> SpokenDetails:
            return SpokenDetails(secret)

    class Description(ProductDescriber):
        def suggest(self, request: DescriptionRequest) -> DescriptionResult:
            pytest.fail("Распознанный контакт не должен попасть к описателю")

    processing.process_job(
        uuid.UUID(job), get_describer=lambda route: Description(), get_transcriber=lambda route: Speech(),
        read_file=lambda *args: pytest.fail("Снимок в БД"),
    )
    result = client.get(f"{voice.path}/jobs/{job}")
    assert result.json()["result"]["error_code"] == VoiceRisk.code
    assert secret not in caplog.text + result.text + repr(_jobs())
    assert not _recordings() and not query("SELECT id FROM photos WHERE review_requested_at IS NOT NULL")
    assert _usage() == (0, 0, 0, 0, 1, 0, 0, 0)


def test_absent_transcriber_releases_both_reservations(client: TestClient, voice: Scenario) -> None:
    job_id = _send(client, voice, wav()).json()["job_id"]
    processing.process_job(
        uuid.UUID(job_id), get_describer=lambda key: pytest.fail("Нельзя запускать описание"),
        read_file=lambda *args: pytest.fail("Нет файлов товара"),
    )
    assert _jobs()[0]["error_code"] == AssistanceUnavailable.code
    assert _usage() == (0, 0, 0, 0, 0, 0, 0, 0)
    assert not _recordings()


def test_split_dictation_does_not_reach_database_or_seller(client: TestClient, voice: Scenario) -> None:
    title = "Настольная лампа"
    text = "С круглой подставкой и белым плафоном"

    class Speech(SpeechTranscriber):
        def transcribe(self, recording: VoiceRecording) -> SpokenDetails:
            return SpokenDetails(f"{title}. {text}")

    class Echo(ProductDescriber):
        def suggest(self, request: DescriptionRequest) -> DescriptionResult:
            return DescriptionResult(MaterialStatus.CLEAR, (), ProductSuggestion(title, None, text))

    job = _send(client, voice, wav()).json()["job_id"]
    processing.process_job(
        uuid.UUID(job), get_describer=lambda key: Echo(), get_transcriber=lambda route: Speech(),
        read_file=lambda *args: pytest.fail("Запрос без фото"),
    )
    result = client.get(f"{voice.path}/jobs/{job}").json()["result"]
    assert result["error_code"] == SuggestionUnavailable.code and result["suggestion"] is None
    row, = _jobs()
    assert row["name"] is row["description"] is None
    assert not _recordings() and _usage() == (0, 0, 1, 0, 1, 0, 0, 0)


def test_voice_through_outbox_removes_audio_before_description(
    client: TestClient, voice: Scenario, monkeypatch: pytest.MonkeyPatch, sent_letters,
    caplog: pytest.LogCaptureFixture,
) -> None:
    calls = []

    class Speech(SpeechTranscriber):
        @staticmethod
        def is_installed() -> bool:
            return True

        def __init__(self, *, api_key: str, timeout_seconds: float, base_url: str) -> None:
            assert base_url == "https://api.deepseek.com"
            assert api_key == "demo-key" and timeout_seconds > 0

        def transcribe(self, recording: VoiceRecording) -> SpokenDetails:
            _assert_no_open_transaction()
            assert recording.content == wav() and recording.duration_ms == 1000
            job, = _jobs()
            assert job["transcription_started"] and not job["description_started"]
            calls.append("speech")
            return SpokenDetails(SPOKEN)

    class Description(ProductDescriber):
        def suggest(self, request: DescriptionRequest) -> DescriptionResult:
            _assert_no_open_transaction()
            assert not _recordings() and request.photos == ()
            job, = _jobs()
            assert job["transcription_completed"] and job["description_started"]
            assert request.details == SpokenDetails(SPOKEN) and SPOKEN not in repr(request)
            calls.append("description")
            # Если исполнитель повторил диктовку, оставляем только независимые поля.
            return DescriptionResult(MaterialStatus.CLEAR, (), ProductSuggestion("Настольная лампа", None, SPOKEN.upper() + "."))

    # Одна замена регистрации распознавания для формы и обработчика в очереди.
    monkeypatch.delitem(app.dependency_overrides, available_models)
    monkeypatch.setattr(settings, "PRODUCT_AI_READY", True)
    monkeypatch.setattr(settings, "DEEPSEEK_API_KEY", "demo-key")
    monkeypatch.setattr(dependencies.DescriptionAdapter, "is_installed", staticmethod(lambda: True))
    monkeypatch.setattr(dependencies, "SpeechAdapter", Speech)
    form = client.get(f"/account/points/{voice.point}/products/new")
    assert "data-voice-start" in form.text
    monkeypatch.setattr(subscriber, "get_describer", lambda key: Description())
    accepted = _send(client, voice, append_chunk(wav(), b"LIST", b"private"))
    assert accepted.status_code == 202, accepted.text
    job_id = accepted.json()["job_id"]
    assert accepted.json()["access"]["remaining_voice_fills"] == 0
    assert accepted.json()["access"]["remaining_fills"] == 1
    assert _send(client, voice, wav()).json() == accepted.json()
    assert _send(client, voice, wav(frames=18000)).status_code == 409
    assert voice.send(client).status_code == 409
    other = replace(voice, key=str(uuid.uuid4()))
    assert _send(client, other, wav()).status_code == 429
    assert _recordings() == [{"content": wav(), "duration_ms": 1000}]
    assert not query("SELECT * FROM product_assistance_job_photos")
    assert _events() == [{"payload": {"job_id": job_id}}]
    assert _usage() == (0, 1, 0, 1, 0, 1, 0, 1)
    deliver_outbox_events()
    subscriber.process_requested_job(job_id)
    assert calls == ["speech", "description"]
    assert not _recordings()
    result = client.get(f"{voice.path}/jobs/{job_id}")
    assert result.json()["result"] == {
        "state": "ready", "error_code": None, "photo_index": None,
        "suggestion": {"name": "Настольная лампа", "category_id": None, "description": None},
    }
    assert _usage() == (1, 0, 1, 0, 1, 0, 1, 0)
    assert _send(client, voice, wav()).json()["state"] == "ready"
    assert SPOKEN.casefold() not in (result.text + str(_jobs()) + str(_events()) + caplog.text).casefold()
    assert "RIFF" not in result.text + caplog.text
    assert not query("SELECT id FROM products")
    assert other.send(client).status_code == 202


@pytest.mark.parametrize("failure, code", [
    ("unclear", SpeechUnclear.code), ("timeout", ProviderUnavailable.code),
    ("revoked", AssistanceUnavailable.code), ("description", ProviderUnavailable.code),
])
def test_failure_charges_only_started_stages(
    client: TestClient, voice: Scenario, failure: str, code: str, caplog: pytest.LogCaptureFixture,
) -> None:
    query("UPDATE product_assistance_settings SET failure_threshold=1, transcriptions=5")
    job_id = _send(client, voice, wav()).json()["job_id"]
    calls = []

    class Speech(SpeechTranscriber):
        def transcribe(self, recording: VoiceRecording) -> SpokenDetails:
            calls.append("speech")
            if failure == "timeout":
                raise TimeoutError(SPOKEN)
            if failure == "unclear":
                return SpokenDetails("  ")
            if failure == "revoked":
                query("UPDATE product_assistance_policies SET voice_allowed=false")
            return SpokenDetails(SPOKEN)

    class Description(ProductDescriber):
        def suggest(self, request: DescriptionRequest) -> DescriptionResult:
            calls.append("description")
            raise TimeoutError(SPOKEN)

    for _ in range(2):
        processing.process_job(
            uuid.UUID(job_id), get_describer=lambda key: Description(), get_transcriber=lambda route: Speech(),
            read_file=lambda *args: pytest.fail("Запрос без снимков"),
        )
    result = client.get(f"{voice.path}/jobs/{job_id}")
    assert result.json()["result"] == {"state": "failed", "error_code": code, "suggestion": None, "photo_index": None}
    assert SPOKEN not in result.text + caplog.text + str(_jobs())
    assert not _recordings()
    assert calls == (["speech", "description"] if failure == "description" else ["speech"])
    assert _usage() == (0, 0, int(failure == "description"), 0, 1, 0, 0, 0)
    if failure == "timeout":
        page = client.get(f"/account/points/{voice.point}/products/new")
        assert "data-voice-paused" in page.text and "data-photo-paused" not in page.text
        fresh = replace(voice, key=str(uuid.uuid4()))
        assert _send(client, fresh, wav()).status_code == 403
        assert fresh.send(client).status_code == 202
        assert not _recordings()


@pytest.mark.parametrize("started", [False, True])
def test_expiration_erases_audio_after_lost_worker(
    client: TestClient, voice: Scenario, started: bool,
) -> None:
    job_id = uuid.UUID(_send(client, voice, wav()).json()["job_id"])
    if started:
        attempt = asyncio.run(processing.claim_materials(job_id, voice_available=True)).attempt
        assert not asyncio.run(processing.start_paid_step(attempt, PaidStep.DESCRIPTION))
        assert asyncio.run(processing.start_paid_step(attempt, PaidStep.TRANSCRIPTION))
        assert not asyncio.run(processing.start_paid_step(attempt, PaidStep.TRANSCRIPTION))
    query("UPDATE product_assistance_jobs SET expires_at=now()")
    worker.clean_up_assistance_jobs()
    if started:
        asyncio.run(processing.release_recording(attempt, recognized=True))
        assert not asyncio.run(processing.start_paid_step(attempt, PaidStep.DESCRIPTION))
    assert not _recordings() and _jobs()[0]["state"] == "expired"
    assert _usage() == (0, 0, 0, 0, int(started), 0, 0, 0)
