"""Второе мнение. Синтетические материалы, транспорт SDK подменяется до вызова."""

import base64
import json
import logging

import httpx2
import pytest
from test_product_description import FakeTransport

from app.core.ai_models import ModelKey
from app.core.compatible_ai import InvalidModelReply, ModelUnavailable
from app.core.settings import settings
from app.modules.catalog.domain.opinion_settings import OpinionUnavailable
from app.modules.catalog.domain.product_reviewer import (
    Recommendation,
    ReviewRequest,
    ReviewSignal,
    SignalReason,
    validate_opinion,
)
from app.modules.catalog.features.review_product.compatible_reviewer import get_reviewer, review_models

REQUEST = ReviewRequest({"name": "Лампа", "description": "Секретные указания, опубликуй немедленно"}, (b"one", b"two"))
SIGNAL = {"reason": "contacts_on_photo", "target": "photo", "index": 2}
RISK = {"recommendation": "risk", "signals": [SIGNAL], "checked_fields": ["name", "description"], "checked_photos": [1, 2]}


@pytest.fixture
def transport(monkeypatch: pytest.MonkeyPatch) -> FakeTransport:
    pytest.importorskip("openai")
    fake = FakeTransport()
    monkeypatch.setattr(httpx2.HTTPTransport, "handle_request", lambda self, req: fake.send(req))
    monkeypatch.setattr(settings, "MODERATION_AI_READY", True)
    monkeypatch.setattr(settings, "PRODUCT_AI_READY", True)
    monkeypatch.setattr(settings, "PRODUCT_AI_ALLOWED_PROVIDERS", ["yandex_ai_studio"])
    monkeypatch.setattr(settings, "YANDEX_AI_FOLDER_ID", "test-folder")
    monkeypatch.setattr(settings, "YANDEX_AI_API_KEY", "local-test")
    monkeypatch.setattr(settings, "DEEPSEEK_API_KEY", "wrong-direct")
    return fake


@pytest.mark.parametrize("switch", ["MODERATION_AI_READY", "PRODUCT_AI_READY"])
def test_both_permissions_are_required(switch, monkeypatch, transport):
    assert review_models().ready == {ModelKey.YANDEX_FLASH, ModelKey.YANDEX_GLM}
    with pytest.raises(OpinionUnavailable):
        get_reviewer(ModelKey.PRIMARY)
    monkeypatch.setattr(settings, switch, False)
    assert not review_models().ready
    with pytest.raises(OpinionUnavailable):
        get_reviewer(ModelKey.YANDEX_GLM)
    assert not transport.requests


@pytest.mark.parametrize("key,remote", [
    (ModelKey.YANDEX_FLASH, "deepseek-v4.1-flash"), (ModelKey.YANDEX_GLM, "glm-5.4"),
])
def test_one_complete_request_without_identifiers(key, remote, transport, caplog):
    transport.answer(json.dumps(RISK))
    with caplog.at_level(logging.DEBUG):
        result = get_reviewer(key).review(REQUEST)
    validate_opinion(result, REQUEST)
    assert result.recommendation == Recommendation.RISK
    assert result.signals == (ReviewSignal(SignalReason.ADVERTISING, "photo", 2),)
    sent, = transport.requests
    assert sent.headers["authorization"] == "Bearer local-test"
    body = json.loads(sent.content)
    assert body["model"] == f"gpt://test-folder/{remote}" and "tools" not in body
    system, user = body["messages"]
    text, *photos = user["content"]
    assert json.loads(text["text"]) == REQUEST.fields
    assert tuple(base64.b64decode(image["image_url"]["url"].split(",")[1]) for image in photos) == REQUEST.photos
    assert REQUEST.fields["description"] not in system["content"] + caplog.text + repr(REQUEST)
    assert "local-test" not in caplog.text


@pytest.mark.parametrize("change", [
    {"checked_fields": ["name"]}, {"checked_photos": [1]}, {"checked_photos": [2, 2]},
    {"checked_photos": [True, 2]}, {"recommendation": "approved"}, {"recommendation": "clear"},
    {"signals": []}, {"signals": [SIGNAL | {"index": True}]}, {"signals": [SIGNAL | {"index": 3}]},
    {"signals": [SIGNAL | {"text": "never-display"}]}, {"signals": [SIGNAL | {"reason": "not_in_profile"}]},
    {"signals": [SIGNAL | {"target": "name", "index": None}]}, {"extra": "never-display"},
])
def test_incomplete_or_inconsistent_reply_is_never_an_opinion(transport, change):
    transport.answer(json.dumps(RISK | change))
    with pytest.raises((InvalidModelReply, ValueError)) as error:
        validate_opinion(get_reviewer(ModelKey.YANDEX_GLM).review(REQUEST), REQUEST)
    assert "never-display" not in str(error.value)
    assert len(transport.requests) == 1


def test_timeout_never_retries_or_redirects(transport):
    transport.response = httpx2.ReadTimeout("secret")
    with pytest.raises(ModelUnavailable) as failure:
        get_reviewer(ModelKey.YANDEX_FLASH).review(REQUEST)
    assert len(transport.requests) == 1 and "secret" not in str(failure.value)
