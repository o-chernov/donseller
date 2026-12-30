"""Путь от виртуального микрофона Chrome до проверки товара. Облако заменено на уровне портов."""

import asyncio
import uuid

import pytest
from browser_product_by_photo import DESCRIPTION, NAME, _login, _upload
from browser_product_voice import START, STOP, enable_voice
from browser_site import live_site
from conftest import query, sign_in_as
from fastapi.testclient import TestClient
from photo_files import jpeg
from playwright.async_api import Page, Route, async_playwright, expect

from app.main import app
from app.modules.product_by_photo.domain.product_describer import (
    DescriptionRequest,
    DescriptionResult,
    MaterialStatus,
    ProductDescriber,
    ProductSuggestion,
)
from app.modules.product_by_photo.domain.speech_transcriber import (
    SpeechTranscriber,
    SpokenDetails,
    VoiceRecording,
)
from app.modules.product_by_photo.features.process_job.service import process_job

SUGGESTIONS = "**/product-by-photo/suggestions"
SPEECH = "Расскажу про свою лампу для стола, сделай короткое описание"


class Speech(SpeechTranscriber):
    def transcribe(self, recording: VoiceRecording) -> SpokenDetails:
        assert recording.content.startswith(b"RIFF") and 0 < recording.duration_ms <= 30000
        return SpokenDetails(SPEECH)


class Description(ProductDescriber):
    def suggest(self, request: DescriptionRequest) -> DescriptionResult:
        assert request.details == SpokenDetails(SPEECH) and request.photos == ()
        category = next(c.id for c in request.categories if c.name == "Дом и быт")
        return DescriptionResult(MaterialStatus.CLEAR, (), ProductSuggestion(NAME, category, DESCRIPTION))


async def _deliver(page: Page, job_id: str) -> None:
    await asyncio.to_thread(
        process_job, uuid.UUID(job_id), get_describer=lambda key: Description(), get_transcriber=lambda route: Speech(),
        read_file=lambda *args: pytest.fail("Галерея не участвует в заполнении голосом"),
    )
    await expect(page.locator("#name")).to_have_value(NAME)
    await expect(page.locator("#description")).to_have_value(DESCRIPTION)
    assert SPEECH not in await page.content()
    assert await page.locator("[data-product-by-photo]").evaluate("""node =>
        !Array.from(new FormData(node.closest("form"))).some(([key]) => /voice|recording|transcript/.test(key))
    """)


async def _record(page: Page) -> None:
    await page.locator(START).click()
    await expect(page.locator(STOP)).to_be_visible()
    await page.wait_for_function("document.querySelector('[data-product-voice] progress').value >= 1")
    await page.locator(STOP).click()


async def _submit_for_review(page: Page) -> None:
    submit = page.get_by_role("button", name="Отправить на проверку")
    await submit.click()
    await expect(page.locator("[data-photo-errors] li")).to_be_visible()
    assert not await asyncio.to_thread(query, "SELECT id FROM products")
    await _upload(page)
    await expect(page.locator("[data-photo-needed]")).to_be_hidden()
    await expect(page.locator("[data-fill]")).to_be_enabled()
    await submit.click()
    await page.wait_for_url("**?notice=product_created#product-*")


async def _without_photo(page: Page, path: str) -> None:
    await page.goto(path)
    async with page.expect_response(SUGGESTIONS) as reply:
        await _record(page)
    response = await reply.value
    assert response.status == 202, await response.text()
    await page.locator("#price").fill("1450")
    await _deliver(page, (await response.json())["job_id"])
    await expect(page.locator("#price")).to_have_value("1450")
    await expect(page.locator("[data-photo-needed]")).to_be_visible()
    await expect(page.locator("[data-selection]")).to_be_hidden()
    await expect(page.locator("[data-fill]")).to_be_hidden()
    await expect(page.locator("[data-remaining-label]")).to_have_text("Осталось сегодня — 9, из них голосом — 2")
    await _submit_for_review(page)


async def _prevented_submit_keeps_voice_job(page: Page, path: str) -> None:
    """Фото ещё нет. Браузер остаётся на форме и должен дождаться ответа."""
    await page.goto(path)
    await expect(page.locator(START)).to_have_accessible_description(
        "До 30 секунд · Без фото. Опишите только товар. Не называйте имена, контакты, адреса и данные документов. "
        "DeepSeek напрямую получит выбранные материалы для проверки на личные данные и заполнения карточки."
    )
    await page.locator("#price").fill("1450")
    await page.locator("#name").fill("Мой черновик")
    await page.locator("#description").fill("Описание продавца перед получением подсказки.")
    await page.locator("#category_id").select_option(index=1)
    async with page.expect_response(SUGGESTIONS) as response:
        await _record(page)
    receipt = await (await response.value).json()
    await page.get_by_role("button", name="Отправить на проверку").click()
    await expect(page.locator("[data-photo-errors] li")).to_be_visible()
    # Вторая отправка отложена загрузчиком. Пока нет id фото, опрос тоже нужен.
    release = asyncio.Event()

    async def hold_upload(route: Route) -> None:
        await release.wait()
        await route.continue_()

    await page.route("**/api/photos", hold_upload, times=1)
    try:
        await page.locator("[data-photo-input][multiple]").set_input_files(
            {"name": "lamp.jpg", "mimeType": "image/jpeg", "buffer": jpeg(800, 600)}
        )
        await page.get_by_role("button", name="Отправить на проверку").click()
        await expect(page.locator("[data-upload-waiting]")).to_be_visible()
        await asyncio.to_thread(
            process_job, uuid.UUID(receipt["job_id"]), get_describer=lambda key: Description(),
            get_transcriber=lambda route: Speech(), read_file=lambda *args: pytest.fail("Заполнение без снимков"),
        )
        await expect(page.locator("#name")).to_have_value("Мой черновик")
        await page.get_by_role("button", name="Заменить поле «Название»").click()
        await expect(page.locator("#name")).to_have_value(NAME)
        await expect(page.locator("[data-photo-needed]")).to_be_visible()
    finally:
        release.set()
    await page.wait_for_url("**?notice=product_created#product-*")
    assert await asyncio.to_thread(query, "SELECT used, reserved FROM product_assistance_seller_usage") == [
        {"used": 3, "reserved": 0}
    ]


async def _lost_receipt(page: Page, path: str) -> None:
    """Уже загруженное фото не попадает в запрос. Смена галереи не отменяет голос."""
    await page.goto(path)
    await _upload(page)
    accepted = []

    async def lose_receipt(route: Route) -> None:
        response = await route.fetch()
        accepted.append((await response.json())["job_id"])
        await route.abort()

    await page.route(SUGGESTIONS, lose_receipt, times=1)
    await _record(page)
    retry = page.get_by_role("button", name="Повторить отправку записи")
    await expect(retry).to_be_visible()
    await expect(page.locator("[data-discard-retry]")).to_be_visible()
    async with page.expect_response(SUGGESTIONS) as reply:
        await retry.click()
    receipt = await (await reply.value).json()
    assert [receipt["job_id"]] == accepted
    await page.locator("[data-photo-remove]").click()
    await _deliver(page, accepted[0])
    await expect(page.locator("[data-remaining-label]")).to_have_text("Осталось сегодня — 8, из них голосом — 1")
    await expect(page.locator("[data-photo-needed]")).to_be_visible()
    await page.locator("[data-undo]").click()
    await expect(page.locator("#name")).to_have_value("")
    await expect(page.locator("[data-photo-needed]")).to_be_hidden()


async def save_voice_policy(admin: Page, tariff: str, *, enabled: bool, maximum: int) -> None:
    """Изменить политику через предпросмотр и сохранение в админке."""
    await admin.goto("/account/catalog/product-by-photo")
    await admin.locator(f"[name={tariff}_voice_allowed]").set_checked(enabled)
    await admin.locator(f"#{tariff}_max_photos_with_voice").fill(str(maximum))
    await admin.get_by_role("button", name="Проверить изменения").click()
    await admin.get_by_role("button", name="Сохранить изменения").click()
    await expect(admin.get_by_role("status")).to_contain_text("Настройки сохранены")


async def _discard_and_change_access(page: Page, admin: Page, path: str) -> None:
    await page.goto(path)
    await page.locator("#price").fill("1570")
    await page.route(SUGGESTIONS, lambda route: route.abort(), times=1)
    await _record(page)
    await page.locator("[data-discard-retry]").click()
    await expect(page.locator(START)).to_be_enabled()
    await expect(page.locator("[data-assistant-status]")).to_contain_text("Локальная запись удалена")

    # На старой странице сервер должен отозвать доступ до включения микрофона.
    await save_voice_policy(admin, "free", enabled=False, maximum=1)
    before = await asyncio.to_thread(query, "SELECT id FROM product_assistance_jobs ORDER BY id")
    await page.locator(START).click()
    await expect(page.locator(START)).to_have_count(0)
    assert await asyncio.to_thread(query, "SELECT id FROM product_assistance_jobs ORDER BY id") == before
    await expect(page.locator("[data-benefits] summary")).to_contain_text("голосом")
    await _upload(page)
    await save_voice_policy(admin, "free", enabled=True, maximum=1)
    async with page.expect_response(SUGGESTIONS) as reply:
        await page.locator("[data-fill]").click()
    assert (await reply.value).status == 409
    await expect(page.locator(START)).to_be_visible()
    await expect(page.locator(START)).to_be_enabled()
    await expect(page.locator("[data-voice-choices] button")).to_have_count(1)
    await expect(page.locator("[data-voice-clear]")).to_have_attribute("aria-pressed", "true")
    await expect(page.locator("#price")).to_have_value("1570")


async def _run_chrome(point: str, monkeypatch: pytest.MonkeyPatch) -> None:
    path = f"/account/points/{point}/products/new"
    async with live_site(monkeypatch) as origin, async_playwright() as playwright:
        browser = await playwright.chromium.launch(
            channel="chrome", args=["--use-fake-device-for-media-stream", "--use-fake-ui-for-media-stream"],
        )
        try:
            page = await browser.new_page(base_url=origin, viewport={"width": 390, "height": 844})
            admin = await browser.new_page(base_url=origin)
            errors = []
            for tab in (page, admin):
                tab.set_default_timeout(10000)
                tab.on("pageerror", lambda error: errors.append(str(error)))
            await _login(page, "ivan@example.com")
            await _login(admin, "settings@example.com")
            await _without_photo(page, path)
            await _lost_receipt(page, path)
            await _discard_and_change_access(page, admin, path)
            await _prevented_submit_keeps_voice_job(page, path)
            assert not errors, errors
        finally:
            await browser.close()


def test_voice_job_in_chrome(monkeypatch: pytest.MonkeyPatch) -> None:
    point = enable_voice(monkeypatch)
    with TestClient(app, base_url="https://testserver") as client:
        sign_in_as(client, "admin", "settings@example.com")
    asyncio.run(_run_chrome(point, monkeypatch))
    assert not query("SELECT job_id FROM product_assistance_job_recordings")
    assert not query("SELECT job_id FROM product_assistance_job_photos")
    assert len(query("SELECT id FROM product_assistance_jobs")) == 3
