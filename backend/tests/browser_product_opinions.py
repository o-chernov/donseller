"""Второе мнение на локальной странице в Chrome. С внешней моделью не связываемся."""

import asyncio

import pytest
from browser_product_by_photo import _login
from browser_site import live_site
from conftest import add_product, deliver_outbox_events, product_id_from, query, seller_with_approved_trade_point
from fastapi.testclient import TestClient
from playwright.async_api import async_playwright, expect
from test_moderation import ADMIN_EMAIL, PRODUCT_QUEUE, _admin_signs_in
from test_photo_publication import _upload
from test_product_opinions import MODELS, Reviewer

from app.main import app
from app.modules.catalog.subscribers import review_requested_product as subscriber
from app.modules.management_app.features.moderation import pages


async def _check(monkeypatch, product, javascript):
    async with live_site(monkeypatch) as origin, async_playwright() as playwright:
        browser = await playwright.chromium.launch(channel="chrome")
        try:
            page = await browser.new_page(
                base_url=origin, viewport={"width": 390, "height": 844}, java_script_enabled=javascript,
            )
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            await _login(page, ADMIN_EMAIL)
            await page.goto(PRODUCT_QUEUE)
            await page.locator(".opinion-settings summary").click()
            form = page.locator("[data-opinion-settings]")
            if javascript:
                await form.locator("[name=provider]").select_option("deepseek")
                await expect(form.locator("[name=model]")).to_have_value("primary")
                await form.locator("[name=provider]").select_option("yandex_ai_studio")
            await form.locator("[name=model]").select_option("yandex_glm")
            await form.locator("[name=enabled]").check()
            await form.locator("[name=daily_limit]").fill("3")
            for width in (320, 390, 1280):
                await page.set_viewport_size({"width": width, "height": 844})
                assert await page.evaluate("document.documentElement.scrollWidth <= innerWidth"), await page.evaluate(
                    """Array.from(document.querySelectorAll('body *')).filter(
                         node => node.getBoundingClientRect().right > innerWidth
                       ).map(node => [node.className, node.offsetWidth]).slice(0, 15)"""
                )
            await form.get_by_role("button", name="Сохранить настройки").click()
            await expect(page.get_by_text("Настройки второго мнения сохранены.")).to_be_visible()
            await page.set_viewport_size({"width": 390, "height": 844})
            async with page.expect_response(f"**/products/{product}/opinion") as response:
                await page.get_by_role("button", name="Получить второе мнение").click()
            assert (await response.value).status == 202
            await expect(page.get_by_text("Готовим второе мнение", exact=False)).to_be_visible()
            await asyncio.to_thread(deliver_outbox_events)
            await page.get_by_role("link", name="Обновить результат").click()
            await expect(page.locator("[data-reason=contacts_on_photo]")).to_contain_text("Фото №2")
            await expect(page.get_by_role("button", name="Отклонить", exact=True)).to_be_visible()
            assert await page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            await page.get_by_role("button", name="Одобрить", exact=True).click()
            await page.get_by_role("dialog").get_by_role("button", name="Одобрить", exact=True).click()
            await expect(page.get_by_text("Товар одобрен.")).to_be_visible()
            await page.locator(".opinion-settings summary").click()
            await expect(form).to_contain_text("Ложных тревог — 1")
            assert not errors
        finally:
            await browser.close()


@pytest.mark.parametrize("javascript", [True, False])
def test_second_opinion_in_chrome(monkeypatch, javascript, sent_letters):
    fake = Reviewer()
    monkeypatch.setattr(pages, "available_review_models", lambda: MODELS)
    monkeypatch.setattr(subscriber, "review_models", lambda: MODELS)
    monkeypatch.setattr(subscriber, "get_reviewer", lambda key: fake)
    with TestClient(app, base_url="https://testserver") as client:
        point = seller_with_approved_trade_point(client)
        product = product_id_from(add_product(client, point, photo_ids=[_upload(client), _upload(client)]))
        _admin_signs_in(client)
    asyncio.run(_check(monkeypatch, product, javascript))
    assert len(fake.calls) == 1
    assert query("SELECT moderator_kind FROM moderation_decisions") == [{"moderator_kind": "admin"}]
