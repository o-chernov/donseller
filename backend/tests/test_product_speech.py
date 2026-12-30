"""Запуск без БД и облака — pytest --noconftest tests/test_product_speech.py."""

import logging

import pytest
from voice_files import append_chunk, wav

from app.modules.product_by_photo.domain.errors import (
    FailureKind,
    InvalidMaterials,
    ProviderUnavailable,
    SpeechUnclear,
)
from app.modules.product_by_photo.domain.inputs import prepare_recording
from app.modules.product_by_photo.domain.speech_transcriber import SpokenDetails, VoiceRecording
from app.modules.product_by_photo.features.process_job.deepseek_speech import DeepSeekSpeechTranscriber


def test_recording_is_normalized_and_bounded() -> None:
    raw = wav(frames=16001)
    assert prepare_recording(append_chunk(raw, b"LIST", b"private")) == VoiceRecording(raw, 1001)
    assert prepare_recording(wav(frames=480000)).duration_ms == 30000
    with pytest.raises(SpeechUnclear):
        prepare_recording(wav(silence=True))


def test_recording_rejects_bad_headers_and_duplicate_audio() -> None:
    raw = wav()
    for data in (
        b"", b"not a wav", raw[:-1], wav(frames=0), wav(frames=480001), wav(rate=44100), wav(channels=2),
        raw[:40] + b"\xff" * 4 + raw[44:], raw[:20] + b"\x03" + raw[21:],
        append_chunk(raw, b"data", b"xx"), append_chunk(raw, b"fmt ", raw[20:36]),
        append_chunk(raw, b"abcd", b"extra"),
    ):
        with pytest.raises(InvalidMaterials):
            prepare_recording(data)


@pytest.mark.parametrize("case", ["ok", "blank", "bad_text", "bad_json", "timeout", "redirect", "busy"])
def test_speech_adapter_one_request_without_disclosure(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, case: str,
) -> None:
    httpx = pytest.importorskip("httpx", reason="Адаптер проверяется с requirements-description.txt")
    recording = prepare_recording(wav())
    secret = "local-test-secret"
    transcript = "Проверка скрытой фразы"
    client = DeepSeekSpeechTranscriber(api_key=secret, timeout_seconds=9)
    requests = []

    def respond(self, request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if case == "timeout":
            raise httpx.ReadTimeout(transcript, request=request)
        if case == "redirect":
            return httpx.Response(307, headers={"Location": "https://example.test/other"})
        if case == "busy":
            return httpx.Response(429, json={"error": transcript}, headers={"Retry-After": "180"})
        if case == "bad_json":
            return httpx.Response(200, text=transcript)
        text = {"blank": "   ", "bad_text": 32}.get(case, f" {transcript}\n")
        return httpx.Response(200, json={"text": text})

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", respond)
    with caplog.at_level(logging.DEBUG):
        if case == "ok":
            details = client.transcribe(recording)
            assert details == SpokenDetails(transcript)
            assert transcript not in repr(details)
        else:
            with pytest.raises(SpeechUnclear if case == "blank" else ProviderUnavailable) as failure:
                client.transcribe(recording)
            assert transcript not in str(failure.value)
            if case == "busy":
                assert failure.value.kind == FailureKind.QUOTA and failure.value.delay == 180
    request, = requests
    assert request.method == "POST" and str(request.url) == "https://api.deepseek.com/v1/tools/asr"
    assert request.headers["authorization"] == "Bearer " + secret
    assert request.extensions["timeout"]["read"] == 9
    assert request.headers["content-type"].startswith("multipart/form-data;")
    body = request.read()
    assert b'name="file"; filename="speech.wav"' in body and recording.content in body
    assert b"audio/wav" in body
    assert secret not in caplog.text and transcript not in caplog.text and "RIFF" not in caplog.text
