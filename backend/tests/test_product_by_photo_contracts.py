"""Границы помощника без обращения к БД, микрофону и облачным клиентам."""

import inspect
from dataclasses import fields
from typing import get_type_hints
from uuid import UUID

import pytest

from app.core.settings import settings
from app.modules.product_by_photo.dependencies import available_models
from app.modules.product_by_photo.domain.access import PhotoAssistanceAccess
from app.modules.product_by_photo.domain.job import JobResult, JobState
from app.modules.product_by_photo.domain.job_recording import JobRecording
from app.modules.product_by_photo.domain.product_describer import (
    DescriptionRequest,
    DescriptionResult,
    ProductDescriber,
    ProductSuggestion,
)
from app.modules.product_by_photo.domain.speech_transcriber import (
    SpeechTranscriber,
    SpokenDetails,
    VoiceRecording,
)
from app.modules.product_by_photo.features.process_job.compatible_description import (
    OpenAICompatibleProductDescriber,
)
from app.modules.product_by_photo.features.process_job.deepseek_speech import (
    DeepSeekSpeechTranscriber,
)
from app.modules.seller_app.features.read_photo_job.service import PhotoJobView
from app.modules.seller_app.features.request_product_suggestion.service import AcceptedSuggestion


@pytest.mark.parametrize("ready, key, description, speech, expected", [
    (False, "demo-key", True, True, (False, False)),
    (True, None, True, True, (False, False)),
    (True, "  ", True, True, (False, False)),
    (True, "demo-key", False, True, (False, False)),
    (True, "demo-key", True, False, (True, False)),
    (True, "demo-key", True, True, (True, True)),
])
def test_build_capabilities_require_explicit_readiness_and_installed_clients(
    monkeypatch: pytest.MonkeyPatch, ready: bool, key: str | None,
    description: bool, speech: bool, expected: tuple[bool, bool],
) -> None:
    monkeypatch.setattr(settings, "PRODUCT_AI_READY", ready)
    monkeypatch.setattr(settings, "DEEPSEEK_API_KEY", key)
    monkeypatch.setattr(OpenAICompatibleProductDescriber, "is_installed", staticmethod(lambda: description))
    monkeypatch.setattr(DeepSeekSpeechTranscriber, "is_installed", staticmethod(lambda: speech))
    models = available_models()
    assert (models.generation_available, models.voice_available) == expected
    assert "demo-key" not in repr(models) and "demo-key" not in repr(settings)


def test_adapters_keep_the_domain_signatures() -> None:
    """Замена исполнителя не меняет типы, имена аргументов и способ вызова."""
    for contract, adapter, method in (
        (ProductDescriber, OpenAICompatibleProductDescriber, "suggest"),
        (SpeechTranscriber, DeepSeekSpeechTranscriber, "transcribe"),
    ):
        assert inspect.isabstract(contract)
        assert issubclass(adapter, contract) and not inspect.isabstract(adapter)
        expected = getattr(contract, method)
        actual = getattr(adapter, method)
        assert inspect.signature(actual) == inspect.signature(expected)
        assert not inspect.iscoroutinefunction(actual)

    assert get_type_hints(ProductDescriber.suggest) == {
        "request": DescriptionRequest,
        "return": DescriptionResult,
    }
    assert get_type_hints(SpeechTranscriber.transcribe) == {
        "recording": VoiceRecording,
        "return": SpokenDetails,
    }


def test_seller_receives_only_status_access_and_suggested_fields() -> None:
    """Ни в квитанции, ни в результате нет записи, расшифровки или настроек облака."""
    assert get_type_hints(AcceptedSuggestion) == {
        "job_id": UUID,
        "state": JobState,
        "access": PhotoAssistanceAccess,
    }
    assert get_type_hints(PhotoJobView) == {
        "job_id": UUID,
        "result": JobResult,
        "access": PhotoAssistanceAccess,
    }
    assert get_type_hints(JobResult) == {
        "state": JobState,
        "suggestion": ProductSuggestion | None,
        "error_code": str | None,
        "photo_index": int | None,
    }
    assert get_type_hints(ProductSuggestion) == {
        "name": str | None,
        "category_id": UUID | None,
        "description": str | None,
    }
    assert {field.name for field in fields(PhotoAssistanceAccess)} == {
        "settings_version", "photo_allowed", "max_photos", "voice_allowed",
        "max_photos_with_voice", "remaining_fills", "remaining_voice_fills", "resets_at",
    }
    for model in (AcceptedSuggestion, PhotoJobView, JobResult, ProductSuggestion, PhotoAssistanceAccess):
        assert model.__dataclass_params__.frozen, model


def test_materials_are_excluded_from_diagnostic_representation() -> None:
    """Случайный repr внутренних объектов не раскрывает исходные материалы."""
    for model, hidden in (
        (VoiceRecording, {"content"}),
        (JobRecording, {"recording"}),
        (SpokenDetails, {"text"}),
        (DescriptionRequest, {"photos", "details"}),
        (DescriptionResult, {"product"}),
    ):
        assert hidden <= {field.name for field in fields(model) if not field.repr}
