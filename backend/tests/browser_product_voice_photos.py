"""Совместная диктовка и снимки в Chrome. Микрофон виртуальный, оба исполнителя локальные."""

import asyncio
import uuid
from dataclasses import replace

import pytest
from assistance_tariff import use_pro
from browser_product_by_photo import DESCRIPTION, NAME, _login, _upload
from browser_product_voice import START, STOP, TIMER
from browser_product_voice_job import SPEECH, SUGGESTIONS, Speech, save_voice_policy
from browser_site import live_site
from conftest import query, seller_with_approved_trade_point, sign_in_as, signed_in_user_id
from fastapi.testclient import TestClient
from playwright.async_api import Page, Route, async_playwright, expect

from app.core.file_storage import get_file_storage
from app.main import app
from app.modules.product_by_photo.dependencies import available_models
from app.modules.product_by_photo.domain.product_describer import (
    DescriptionRequest,
    DescriptionResult,
    MaterialStatus,
    ProductDescriber,
    ProductSuggestion,
)
from app.modules.product_by_photo.domain.settings import DescriptionModelKey
from app.modules.product_by_photo.domain.speech_transcriber import SpokenDetails
from app.modules.product_by_photo.features.process_job.service import process_job

CHOICE = "[data-voice-choices] button"
MARKED = CHOICE + "[aria-pressed=true]"
STATUS = "[data-assistant-status]"


async def _gallery(page: Page) -> list[str]:
    return await page.locator("[data-photo-id]:enabled").evaluate_all("nodes => nodes.map(n => n.value)")


async def _start(page: Page, count: int) -> None:
    await expect(page.locator(MARKED)).to_have_count(count)
    await page.locator(START).click()
    await expect(page.locator(STOP)).to_be_visible()
    await expect(page.locator("[data-voice-attachments]")).to_be_hidden()
    await expect(page.locator(TIMER)).to_contain_text(f"· {count} фото" if count else "· Без фото")
    await page.wait_for_function("document.querySelector('[data-product-voice] progress').value >= 1")


async def _send(page: Page, count: int) -> str:
    await _start(page, count)
    async with page.expect_response(SUGGESTIONS) as reply:
        await page.locator(STOP).click()
    response = await reply.value
    assert response.status == 202, await response.text()
    return (await response.json())["job_id"]


async def _deliver(job_id: str, expected: list[str]) -> None:
    job = uuid.UUID(job_id)
    rows = await asyncio.to_thread(
        query, "SELECT photo_id FROM product_assistance_job_photos WHERE job_id=:job ORDER BY position", job=job,
    )
    assert [str(row["photo_id"]) for row in rows] == expected
    requests = []

    class Description(ProductDescriber):
        def suggest(self, request: DescriptionRequest) -> DescriptionResult:
            requests.append(request)
            category = next(c.id for c in request.categories if c.name == "Дом и быт")
            return DescriptionResult(MaterialStatus.CLEAR, (), ProductSuggestion(NAME, category, DESCRIPTION))

    await asyncio.to_thread(
        process_job, job, get_describer=lambda key: Description(), get_transcriber=lambda route: Speech(),
        read_file=get_file_storage().read,
    )
    request, = requests
    assert request.details == SpokenDetails(SPEECH) and len(request.photos) == len(expected)
    assert all(photo[8:12] == b"WEBP" for photo in request.photos)


async def _select_and_retry(page: Page, path: str) -> None:
    await page.goto(path)
    await _upload(page, 5)
    await page.locator("#price").fill("1450")
    ids = await _gallery(page)
    choices = page.locator(CHOICE)
    await expect(choices).to_have_count(5)
    await expect(page.locator(MARKED)).to_have_count(0)
    await expect(page.locator("[data-voice-clear]")).to_have_attribute("aria-pressed", "true")
    await choices.last.click()
    await page.locator("[data-voice-clear]").click()
    await expect(page.locator(MARKED)).to_have_count(0)
    await choices.nth(3).press("Space")
    await choices.nth(1).press("Enter")
    await expect(choices.first).to_be_disabled()
    await expect(page.locator("[data-selection]")).to_have_text("Для ИИ выбрано 5 из 5")
    await page.locator("[data-choose-photos]").click()
    await page.locator("[data-choices] button").nth(1).click()
    await page.locator("[data-choose-photos]").click()
    await expect(page.locator(MARKED)).to_have_count(2)
    for width in (320, 390, 430, 768, 1280):
        await page.set_viewport_size({"width": width, "height": 844})
        assert await page.evaluate("document.documentElement.scrollWidth <= innerWidth"), width
        assert await choices.evaluate_all("nodes => nodes.every(n => n.offsetWidth >= 44 && n.offsetHeight >= 44)")
    await page.set_viewport_size({"width": 390, "height": 844})
    accepted = []

    async def lose_receipt(route: Route) -> None:
        response = await route.fetch()
        accepted.append((await response.json())["job_id"])
        await route.abort()

    await page.route(SUGGESTIONS, lose_receipt, times=1)
    await _start(page, 2)
    await page.locator(STOP).click()
    async with page.expect_response(SUGGESTIONS) as reply:
        await page.get_by_role("button", name="Повторить отправку записи").click()
    receipt = await (await reply.value).json()
    assert [receipt["job_id"]] == accepted
    assert await _gallery(page) == ids
    await page.locator("[data-photo-remove]").last.click()
    await page.locator("#description").fill("Своё описание настольной лампы")
    await _deliver(accepted[0], [ids[1], ids[3]])
    await expect(page.locator("#name")).to_have_value(NAME)
    await expect(page.locator("#price")).to_have_value("1450")
    await expect(page.locator(MARKED)).to_have_count(0)
    await expect(page.locator("[data-remaining-label]")).to_contain_text("Осталось сегодня — 9")
    await expect(page.locator(".suggested-field__option")).to_be_visible()
    await page.locator("[data-photo-remove]").nth(1).click()
    await expect(page.locator(".suggested-field__option")).to_have_count(0)
    await expect(page.locator("#description")).to_have_value("Своё описание настольной лампы")
    await page.locator("[data-undo]").click()


async def _changed_gallery(page: Page) -> None:
    await page.locator(CHOICE).first.click()
    await _start(page, 1)
    await page.locator("[data-photo-remove]").first.click()
    await expect(page.locator("[data-voice-status]")).to_contain_text("Запись отменена")
    assert len(await asyncio.to_thread(query, "SELECT id FROM product_assistance_jobs")) == 1

    ids = await _gallery(page)
    await page.locator(CHOICE).first.click()
    job = await _send(page, 1)
    await page.locator("[data-photo-remove]").first.click()
    await expect(page.locator(STATUS)).to_contain_text("Выбор фото изменился")
    await _deliver(job, [ids[0]])
    await expect(page.locator("#name")).to_have_value("")


async def _change_limits(page: Page, admin: Page, path: str) -> None:
    await page.goto(path)
    await _upload(page, 5)
    ids = await _gallery(page)
    choices = page.locator(CHOICE)
    await choices.first.click()
    await choices.last.click()
    await _start(page, 2)
    # Лимит меняется уже после успешной проверки перед включением микрофона.
    await save_voice_policy(admin, "pro", enabled=True, maximum=1)
    async with page.expect_response(SUGGESTIONS) as reply:
        await page.locator(STOP).click()
    assert (await reply.value).status == 409
    await expect(page.locator(STATUS)).to_contain_text("Условия изменились")
    await expect(page.locator("[data-voice-selection-hint]")).to_be_visible()
    await expect(page.locator(MARKED)).to_have_count(2)
    await expect(page.locator(START)).to_be_disabled()
    await choices.last.click()
    await expect(page.locator(START)).to_be_enabled()

    for limit in (0, 5):
        await save_voice_policy(admin, "pro", enabled=True, maximum=limit)
        async with page.expect_response(SUGGESTIONS) as reply:
            await page.locator("[data-fill]").click()
        assert (await reply.value).status == 409
        await expect(page.locator(CHOICE)).to_have_count(limit)
        await expect(page.locator(MARKED)).to_have_count(0)
        for index in range(limit):
            await choices.nth(index).click()
        job = await _send(page, limit)
        await _deliver(job, ids[:limit])
        await expect(page.locator("#description")).to_have_value(DESCRIPTION)
        if not limit:
            await page.locator("[data-undo]").click()
    assert await _gallery(page) == ids
    await page.locator("#price").fill("1590")
    await page.get_by_role("button", name="Отправить на проверку").click()
    await page.wait_for_url("**?notice=product_created#product-*")
    saved = await asyncio.to_thread(query, "SELECT photo_id FROM product_photos ORDER BY position")
    assert [str(row["photo_id"]) for row in saved] == ids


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
            await _select_and_retry(page, path)
            await _changed_gallery(page)
            await _change_limits(page, admin, path)
            assert not errors, errors
        finally:
            await browser.close()


def test_voice_photos_in_chrome(monkeypatch: pytest.MonkeyPatch) -> None:
    ready = replace(available_models(), ready=frozenset({DescriptionModelKey.PRIMARY}), transcription_available=True)
    monkeypatch.setitem(app.dependency_overrides, available_models, lambda: ready)
    with TestClient(app, base_url="https://testserver") as client:
        point = seller_with_approved_trade_point(client)
        use_pro(monkeypatch, signed_in_user_id())
        client.cookies.clear()
        sign_in_as(client, "admin", "settings@example.com")
        query("UPDATE product_assistance_settings SET enabled=true, fills=15, descriptions=20, transcriptions=10")
        query("UPDATE product_assistance_policies SET daily_fill_limit=10")
    asyncio.run(_run_chrome(point, monkeypatch))
    usage, = query("SELECT used, reserved FROM product_assistance_seller_usage")
    assert usage == {"used": 4, "reserved": 0}
    assert not query("SELECT job_id FROM product_assistance_job_recordings")
    assert not query("SELECT job_id FROM product_assistance_job_photos")
