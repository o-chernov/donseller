"""Локальная запись в Chrome. Запуск из backend — pytest tests/browser_product_voice.py.

Chrome получает виртуальный микрофон. Для автономной проверки подменяем
получателя WAV. Работа MediaRecorder и декодера настоящая.
"""

import asyncio
import base64
import io
import struct
import wave
from dataclasses import replace

import pytest
from browser_site import live_site
from conftest import GOOD_PASSWORD, query, seller_with_approved_trade_point
from fastapi.testclient import TestClient
from playwright.async_api import Page, async_playwright, expect

from app.main import app
from app.modules.product_by_photo.dependencies import available_models
from app.modules.product_by_photo.domain.settings import DescriptionModelKey

START = "[data-voice-start]"
STOP = "[data-voice-stop]"
CONFIRM = "[data-voice-confirm]"
CANCEL = "[data-voice-cancel]"
TIMER = "[data-voice-timer]"
STATUS = "[data-voice-status]"


async def _open(page: Page, path: str) -> None:
    await page.goto(path)
    await expect(page.locator("[data-fill]")).to_be_visible()
    await expect(page.locator(START)).to_be_visible()
    await page.evaluate("""async () => {
        window.tracks = [];
        window.submissions = [];
        const original = navigator.mediaDevices.getUserMedia.bind(navigator.mediaDevices);
        window.capture = async options => {
            const stream = await original(options);
            tracks.push(...stream.getTracks());
            return stream;
        };
        navigator.mediaDevices.getUserMedia = capture;
        window.acceptWav = async wav => {
            const head = new DataView(await wav.slice(0, 44).arrayBuffer());
            const text = start => String.fromCharCode(...new Uint8Array(head.buffer, start, 4));
            submissions.push({
                type: wav.type, size: wav.size, header: [0, 8, 12, 36].map(text),
                length: head.getUint32(4, true), pcm: head.getUint16(20, true),
                channels: head.getUint16(22, true), rate: head.getUint32(24, true),
                bits: head.getUint16(34, true), bytes: head.getUint32(40, true),
                stopped: tracks.every(track => track.readyState === "ended"),
            });
        };
    }""")
    await expect(page.locator(START)).to_be_enabled()
    await expect(page.locator("[data-remaining-label]")).to_have_text("Осталось сегодня — 10, из них голосом — 3")
    assert await page.evaluate("tracks.length === 0")


def _assert_wav(data: dict) -> None:
    size = data["size"]
    assert 44 < size <= 960_044 and size % 2 == 0
    assert data == {
        "type": "audio/wav", "size": size, "header": ["RIFF", "WAVE", "fmt ", "data"],
        "length": size - 8, "pcm": 1, "channels": 1, "rate": 16000, "bits": 16,
        "bytes": size - 44, "stopped": True,
    }


async def _check_conversion(page: Page) -> None:
    """Стерео 48 кГц, разные каналы, запись длиннее разрешённого времени."""
    raw = io.BytesIO()
    with wave.open(raw, "wb") as file:
        file.setparams((2, 2, 48000, 0, "NONE", "NONE"))
        file.writeframes(struct.pack("<hh", 24576, -8192) * 60000)
    result = await page.evaluate("""async data => {
        const { voiceWav } = await import("/static/js/product-voice-wav.js");
        const bytes = Uint8Array.from(atob(data), c => c.charCodeAt(0));
        const wav = await voiceWav(new Blob([bytes], {type:"audio/wav"}), 1);
        const mono = new DataView(await wav.arrayBuffer());
        return [wav.size, mono.getInt16(8044, true)];
    }""", base64.b64encode(raw.getvalue()).decode())
    assert result[0] == 32_044 and abs(result[1] - 8192) < 10


async def _record(page: Page) -> None:
    await page.locator(START).click()
    await expect(page.locator(STOP)).to_be_visible()
    await expect(page.locator("[data-fill]")).to_be_hidden()
    await expect(page.locator(TIMER)).to_contain_text("из 00:30 · Без фото")
    assert await page.evaluate("tracks.filter(track => track.readyState === 'live').length === 1")


async def _manual(page: Page) -> None:
    await page.locator("#name").fill("Своё название")
    await _record(page)
    await expect(page.locator("#description")).to_be_editable()
    assert await page.evaluate("""() => {
        const form = document.querySelector("[data-product-voice]").closest("form");
        return !Array.from(new FormData(form)).some(([key]) => /voice|recording|transcript/.test(key));
    }""")
    for width in (320, 390, 430, 768, 1280):
        await page.set_viewport_size({"width": width, "height": 844})
        assert await page.evaluate("document.documentElement.scrollWidth <= innerWidth"), width
        assert await page.locator(STOP).evaluate("node => node.offsetHeight >= 48")
    await page.set_viewport_size({"width": 390, "height": 844})
    await page.wait_for_function("document.querySelector('[data-product-voice] progress').value >= 1")
    await page.locator(STOP).evaluate("button => { button.click(); button.click(); }")
    await expect(page.locator(START)).to_be_visible()
    wav, = await page.evaluate("submissions")
    _assert_wav(wav)
    await expect(page.locator("#name")).to_have_value("Своё название")
    await expect(page.locator("[data-fill]")).to_be_visible()


async def _until_limit(page: Page) -> None:
    await _record(page)
    await expect(page.locator(CONFIRM)).to_be_visible(timeout=37_000)
    assert await page.evaluate("tracks.every(track => track.readyState === 'ended')")
    assert await page.evaluate("submissions.length") == 1
    await expect(page.locator(TIMER)).to_have_text("00:30 из 00:30 · Без фото")
    await expect(page.locator(STOP)).to_be_hidden()
    await page.locator(CONFIRM).evaluate("button => { button.click(); button.click(); }")
    await expect(page.locator(START)).to_be_visible()
    _, wav = await page.evaluate("submissions")
    _assert_wav(wav)
    assert wav["bytes"] > 28 * 32000


async def _assert_idle(page: Page) -> None:
    await expect(page.locator(START)).to_be_visible()
    await expect(page.locator(TIMER)).to_be_hidden()
    await expect(page.locator("[data-fill]")).to_be_visible()
    assert await page.evaluate("tracks.every(track => track.readyState === 'ended')")
    assert not await page.evaluate("submissions.length")


async def _permission_and_interruptions(page: Page) -> None:
    await page.evaluate("() => { window.savedRecorder = MediaRecorder; window.MediaRecorder = undefined; }")
    await page.locator(START).click()
    await expect(page.locator(STATUS)).to_contain_text("запись недоступна")
    await _assert_idle(page)
    await page.evaluate("() => { window.MediaRecorder = window.savedRecorder; }")
    await page.evaluate("""() => {
        navigator.mediaDevices.getUserMedia = async () => { throw new DOMException("", "NotAllowedError"); };
    }""")
    await page.locator(START).click()
    await expect(page.locator(STATUS)).to_contain_text("Нет доступа к микрофону")
    await _assert_idle(page)
    await expect(page.locator("#name")).to_be_editable()

    # Разрешение дали уже после отмены. Новый сеанс при этом продолжает запись.
    await page.evaluate("""() => {
        navigator.mediaDevices.getUserMedia = options => new Promise(resolve => {
            window.allowLate = async () => resolve(await capture(options));
        });
    }""")
    await page.locator(START).click()
    await expect(page.locator(STATUS)).to_contain_text("Разрешите доступ")
    await page.locator(CANCEL).click()
    await _assert_idle(page)
    await page.evaluate("() => { navigator.mediaDevices.getUserMedia = capture; }")
    await _record(page)
    await page.evaluate("allowLate()")
    await page.wait_for_function("tracks.length === 2 && tracks[1].readyState === 'ended'")
    assert await page.evaluate("tracks[0].readyState === 'live'")
    await page.locator(CANCEL).press("Enter")
    await _assert_idle(page)

    await _record(page)
    await page.evaluate("""() => {
        const track = tracks.at(-1);
        track.stop();
        track.dispatchEvent(new Event("ended"));
    }""")
    await expect(page.locator(STATUS)).to_contain_text("Запись прервалась")
    await _assert_idle(page)


async def _deadline_and_cancellation(page: Page) -> None:
    # Клик обрабатывается за пределом времени раньше очередного вызова таймера.
    await _record(page)
    await page.wait_for_function("document.querySelector('[data-product-voice] progress').value >= 1")
    await page.locator(STOP).evaluate("""button => {
        const now = performance.now.bind(performance);
        performance.now = () => now() + 30000;
        button.click();
        button.click();
        delete performance.now;
    }""")
    await expect(page.locator(CONFIRM)).to_be_visible()
    assert not await page.evaluate("submissions.length")
    await page.locator(CANCEL).click()
    await _assert_idle(page)

    # Отмена при обработке уже остановленного микрофона не передаёт поздний WAV.
    await page.evaluate("""() => {
        const original = OfflineAudioContext.prototype.decodeAudioData;
        OfflineAudioContext.prototype.decodeAudioData = function(data) {
            return new Promise(resolve => {
                window.decodeLater = async () => {
                    OfflineAudioContext.prototype.decodeAudioData = original;
                    resolve(await original.call(this, data));
                };
            });
        };
    }""")
    await _record(page)
    await page.wait_for_function("document.querySelector('[data-product-voice] progress').value >= 1")
    await page.locator(STOP).click()
    await page.wait_for_function("typeof window.decodeLater === 'function'")
    await page.locator(CANCEL).click()
    await page.evaluate("decodeLater()")
    await _assert_idle(page)


async def _leave(page: Page) -> None:
    await _record(page)
    await page.evaluate("""() => {
        Object.defineProperty(document, 'hidden', { value: true, configurable: true });
        document.dispatchEvent(new Event('visibilitychange'));
        delete document.hidden;
    }""")
    await _assert_idle(page)
    await _record(page)
    await page.evaluate("""() => {
        const form = document.querySelector("[data-product-voice]").closest("form");
        form.addEventListener("submit", event => event.preventDefault(), { once: true });
        form.dispatchEvent(new Event("submit", { bubbles: true, cancelable: true }));
    }""")
    await _assert_idle(page)
    await _record(page)
    # При навигации проверяем только состояние дорожек. Запись нигде не сохраняем.
    await page.evaluate("""() => {
        window.addEventListener("pagehide", () => {
            sessionStorage.voiceClosed = String(tracks.every(t => t.readyState === "ended") && !submissions.length);
        });
    }""")
    await page.goto("/account/points")
    assert await page.evaluate("sessionStorage.voiceClosed") == "true"


async def _run_chrome(point: str, monkeypatch: pytest.MonkeyPatch) -> None:
    path = f"/account/points/{point}/products/new"
    async with live_site(monkeypatch) as origin, async_playwright() as playwright:
        browser = await playwright.chromium.launch(
            channel="chrome", args=["--use-fake-device-for-media-stream", "--use-fake-ui-for-media-stream"],
        )
        try:
            page = await browser.new_page(base_url=origin, viewport={"width": 390, "height": 844})
            page.set_default_timeout(7000)
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            await page.goto("/login")
            await page.locator("#email").fill("ivan@example.com")
            await page.locator("#password").fill(GOOD_PASSWORD)
            await page.get_by_role("button", name="Войти").click()
            await page.wait_for_url("**/account/points**")
            writes = []
            page.on("request", lambda req: writes.append(req.method) if req.method != "GET" else None)
            await page.route("**/static/js/product-voice-controls.js", lambda route: route.fulfill(
                content_type="text/javascript", body="""
                    import { bindProductVoice as bind } from "./product-voice-controls.js?actual";
                    export function bindProductVoice(panel, submit, options) {
                        return bind(panel, wav => window.acceptWav(wav), options);
                    }
                """,
            ))
            await _open(page, path)
            await _check_conversion(page)
            await _permission_and_interruptions(page)
            await _deadline_and_cancellation(page)
            await _leave(page)
            await _open(page, path)
            # Без связи с сайтом не запрашиваем микрофон даже в старой вкладке.
            await page.context.set_offline(True)
            await page.locator(START).click()
            await expect(page.locator(STATUS)).to_contain_text("Не удалось проверить доступ")
            await _assert_idle(page)
            await page.context.set_offline(False)
            await _manual(page)
            await _until_limit(page)
            assert not writes and not errors, (writes, errors)
        finally:
            await browser.close()


def enable_voice(monkeypatch: pytest.MonkeyPatch) -> str:
    """Голос выдан обычному продавцу через политику его тарифа."""
    ready = replace(available_models(), ready=frozenset({DescriptionModelKey.PRIMARY}), transcription_available=True)
    monkeypatch.setitem(app.dependency_overrides, available_models, lambda: ready)
    with TestClient(app, base_url="https://testserver") as client:
        point = seller_with_approved_trade_point(client)
        query("UPDATE product_assistance_settings SET enabled=true, fills=15, descriptions=20, transcriptions=3")
        query("UPDATE product_assistance_policies SET daily_fill_limit=10, voice_allowed=true")
    return point


def test_product_voice_in_chrome(monkeypatch: pytest.MonkeyPatch) -> None:
    asyncio.run(_run_chrome(enable_voice(monkeypatch), monkeypatch))
    assert not query("SELECT * FROM product_assistance_jobs")
    assert not query("SELECT * FROM product_assistance_seller_usage")
