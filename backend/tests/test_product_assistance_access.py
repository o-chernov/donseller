"""Чистые проверки тарифов, сочетаний входов и квот без БД и облачных клиентов."""

import uuid
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from app.core.errors import ValidationFailed
from app.modules.product_by_photo.dependencies import available_models
from app.modules.product_by_photo.domain.access import assistance_form, resolve_photo_assistance
from app.modules.product_by_photo.domain.errors import AssistanceUnavailable, InvalidMaterials
from app.modules.product_by_photo.domain.inputs import validate_inputs
from app.modules.product_by_photo.domain.settings import (
    AssistanceSettings,
    DescriptionModelKey,
    DescriptionSettings,
    DescriptionStyle,
    ProjectLimits,
    QualityProfile,
    validate_settings,
)
from app.modules.product_by_photo.domain.speech_transcriber import VoiceRecording
from app.modules.product_by_photo.domain.tariff_policy import TariffPolicy
from app.modules.product_by_photo.domain.usage import Counter, ProjectUsage
from app.modules.tariffs.domain.tariff import TARIFF_LIMITS, SellerTariff, Tariff

DAY = datetime(2026, 12, 15, 21, tzinfo=UTC)
USAGE = ProjectUsage(DAY, DAY + timedelta(days=1), Counter(1, 1), Counter(2, 1), Counter(1, 1))
SELLER = Counter(0, 0)
FREE = SellerTariff(Tariff.FREE, TARIFF_LIMITS[Tariff.FREE])
PRO = SellerTariff(Tariff.PRO, TARIFF_LIMITS[Tariff.PRO])
BASIC_POLICY = TariffPolicy(Tariff.FREE, True, 1, False, 1, 4)
PRO_POLICY = TariffPolicy(Tariff.PRO, True, 5, True, 2, 15)
SETTINGS = AssistanceSettings(
    2, True, ProjectLimits(10, 10, 5),
    DescriptionSettings(
        DescriptionModelKey.PRIMARY, QualityProfile.STANDARD, DescriptionStyle.NEUTRAL, 180, ""
    ),
    (BASIC_POLICY, PRO_POLICY),
)
READY = replace(available_models(), transcription_available=True, ready=frozenset({DescriptionModelKey.PRIMARY}))
RECORDING = VoiceRecording(b"audio", 30_000)


def test_separate_photo_and_voice_inputs_never_truncate_or_fall_back() -> None:
    photos = tuple(str(uuid.uuid4()) for _ in range(5))
    free = resolve_photo_assistance(FREE, SETTINGS, USAGE, SELLER)
    pro = resolve_photo_assistance(PRO, SETTINGS, USAGE, SELLER)
    assert validate_inputs(free, photos[:1], None).photo_ids == (uuid.UUID(photos[0]),)
    with pytest.raises(AssistanceUnavailable):
        validate_inputs(free, photos[:1], RECORDING)
    with pytest.raises(InvalidMaterials):
        validate_inputs(free, photos[:2], None)
    assert validate_inputs(pro, photos, None).photo_ids == tuple(map(uuid.UUID, photos))
    assert validate_inputs(pro, (), RECORDING).photo_ids == ()
    assert validate_inputs(pro, photos[:2], RECORDING).recording is RECORDING
    for ids, recording in [
        (photos[:3], RECORDING),
        (photos[:1] * 2, None),
        ((), None),
        (("invalid",), RECORDING),
        ((), VoiceRecording(b"", 30)),
        ((), VoiceRecording(b"audio", 30_001)),
        ((), VoiceRecording(b"audio", 0)),
    ]:
        with pytest.raises(InvalidMaterials):
            validate_inputs(pro, ids, recording)


def test_dedicated_voice_mode_works_without_photos_or_photo_permission() -> None:
    voice = replace(BASIC_POLICY, photo_allowed=False, voice_allowed=True, max_photos_with_voice=0)
    settings = replace(SETTINGS, policies=(voice, PRO_POLICY))
    validate_settings(settings, READY)
    form = assistance_form(FREE, settings, USAGE, SELLER)
    assert not form.access.photo_allowed and form.access.voice_allowed
    assert form.access.remaining_fills == form.access.remaining_voice_fills == 3
    assert form.benefits.max_photos == 5 and form.benefits.max_photos_with_voice == 2
    assert not form.benefits.voice
    assert validate_inputs(form.access, (), RECORDING).photo_ids == ()
    photo = (str(uuid.uuid4()),)
    with pytest.raises(AssistanceUnavailable):
        validate_inputs(form.access, photo, None)
    with pytest.raises(InvalidMaterials):
        validate_inputs(form.access, photo, RECORDING)


def test_disabled_and_missing_policies_close_access() -> None:
    for settings in (
        replace(SETTINGS, enabled=False),
        replace(SETTINGS, policies=(PRO_POLICY,)),
        replace(SETTINGS, policies=(replace(BASIC_POLICY, photo_allowed=False), PRO_POLICY)),
    ):
        assert assistance_form(FREE, settings, USAGE, SELLER) is None
        access = resolve_photo_assistance(FREE, settings, USAGE, SELLER)
        assert access.remaining_fills == access.remaining_voice_fills == 0
        assert access.max_photos == access.max_photos_with_voice == 0


def test_each_counter_includes_reservations_and_cannot_go_negative() -> None:
    access = resolve_photo_assistance(PRO, SETTINGS, USAGE, SELLER)
    assert access.remaining_fills == 7 and access.remaining_voice_fills == 3
    for field in ("fills", "descriptions", "transcriptions"):
        usage = replace(USAGE, **{field: Counter(8, 2)})
        access = resolve_photo_assistance(PRO, SETTINGS, usage, SELLER)
        assert access.remaining_voice_fills == 0
        assert access.remaining_fills == (7 if field == "transcriptions" else 0)
    assert resolve_photo_assistance(PRO, SETTINGS, USAGE, Counter(15, 2)).remaining_fills == 0


def test_model_and_activation_constraints_apply_before_writing() -> None:
    model = READY.descriptions[0]
    for models, fields in [
        ((), {"model"}),
        ((replace(model, profiles=()),), {"quality"}),
        ((replace(model, max_photos=1, accepts_text_only=False),),
         {"pro_max_photos", "pro_max_photos_with_voice", "pro_voice_allowed"}),
    ]:
        with pytest.raises(ValidationFailed) as failure:
            validate_settings(SETTINGS, replace(READY, descriptions=models))
        assert {error.field for error in failure.value.errors} == fields
    with pytest.raises(ValidationFailed) as failure:
        validate_settings(
            replace(SETTINGS, limits=ProjectLimits(0, 0, 0),
                    policies=(replace(BASIC_POLICY, daily_fill_limit=0), PRO_POLICY)), READY,
        )
    assert {error.field for error in failure.value.errors} == {
        "fills", "descriptions", "transcriptions", "free_daily_fill_limit",
    }
    with pytest.raises(ValidationFailed):
        validate_settings(replace(SETTINGS, policies=(PRO_POLICY, PRO_POLICY)), READY)
    # Без распознавания можно активировать только фото. Предел вложений остаётся.
    photos_only = replace(
        SETTINGS, policies=(BASIC_POLICY, replace(PRO_POLICY, voice_allowed=False)),
        limits=replace(SETTINGS.limits, transcriptions=0),
    )
    validate_settings(photos_only, replace(READY, transcription_available=False))
    assert photos_only.policies[1].max_photos_with_voice == 2
