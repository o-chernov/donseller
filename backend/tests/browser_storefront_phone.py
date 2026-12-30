"""Явный запуск из backend с Playwright и Chrome — pytest tests/browser_storefront_phone.py.

Как и остальные интеграционные тесты, использует пересоздаваемую donseller_test.
Обычный прогон pytest не требует установленного браузера.
"""

import asyncio
import uuid
from datetime import UTC, datetime

import pytest
from browser_site import live_site
from conftest import (
    GOOD_PASSWORD,
    add_product,
    csrf_token_from,
    product_id_from,
    query,
    seller_with_approved_trade_point,
    trade_point_slug,
)
from fastapi.testclient import TestClient
from playwright.async_api import Browser, Page, async_playwright, expect

from app.core import csrf
from app.core.database import worker_session
from app.core.rate_limit import InMemoryRateLimiter
from app.main import app
from app.modules.catalog.domain.phone_reveal_count import (
    PhoneRevealSource,
    find_reveal_counts,
    reveal_month,
)
from app.modules.site.features.reveal_phone import pages as phone_pages

# Вымышленный номер из серии 555-01xx. Ссылку проверяем без звонка.
NUMBER = "+12025550123"


async def _counts(point: str) -> tuple[int, int]:
    async with worker_session() as session:
        counts = await find_reveal_counts(session, uuid.UUID(point), reveal_month(datetime.now(UTC)))
    return counts.get(PhoneRevealSource.STOREFRONT, 0), counts.get(PhoneRevealSource.PRODUCT, 0)


async def _check_guest(page: Page, point: str, shop: str, product: str) -> None:
    # Не открывать системный диалог и не менять буфер обмена пользователя.
    await page.add_init_script("""
        Object.defineProperty(navigator, "share", {
            value: async ({url}) => { window.sharedUrl = url; }
        });
        Object.defineProperty(navigator, "clipboard", {
            value: {writeText: async url => { window.copiedUrl = url; }}
        });
    """)
    posts = []
    page.on("request", lambda req: posts.append(req.url) if req.method == "POST" else None)
    assert await _counts(point) == (0, 0)
    for path, totals in [(shop, (1, 0)), (f"{shop}/products/{product}", (1, 1))]:
        posts.clear()
        await page.goto(path)
        share = page.locator("[data-share-url]")
        await share.click()
        assert await page.evaluate("window.sharedUrl") == await share.get_attribute("href")
        form = page.locator("[data-reveal-phone]")
        button = form.get_by_role("button", name="Показать телефон")
        async with page.expect_response(lambda res: res.request.method == "POST") as result:
            await button.click()
        response = await result.value
        assert response.status == 200 and response.url == shop + "/phone"
        await expect(form.locator("a")).to_have_attribute("href", f"tel:{NUMBER}")
        assert page.url == path
        assert posts == [shop + "/phone"]
        assert await _counts(point) == totals
        # Повтор того же подписанного действия возвращает номер без второго показа.
        original = response.request
        replay = await page.request.post(
            response.url,
            headers={"Content-Type": original.headers["content-type"], "Origin": csrf.SITE_ORIGIN},
            data=original.post_data_buffer,
        )
        assert replay.ok and f"tel:{NUMBER}" in await replay.text()
        assert await _counts(point) == totals

    # Устаревшая форма после потери CSRF-cookie не раскрывает номер.
    await page.goto(shop)
    await page.context.clear_cookies()
    button = page.locator("[data-reveal-phone] button")
    async with page.expect_response(shop + "/phone") as result:
        await button.click()
    assert (await result.value).status == 403
    await expect(button).to_have_text("Обновите страницу")
    await expect(button).to_be_enabled()
    assert await _counts(point) == (1, 1)


async def _check_owner(page: Page, point: str, shop: str) -> None:
    await page.goto("/login")
    await page.locator("#email").fill("ivan@example.com")
    await page.locator("#password").fill(GOOD_PASSWORD)
    await page.get_by_role("button", name="Войти").click()
    await page.wait_for_url("**/account/points**")
    await page.goto(shop)
    # Прерванное соединение не должно лишить владельца возможности повторить действие.
    button = page.locator("[data-reveal-phone] button")
    await page.context.set_offline(True)
    await button.click()
    await expect(button).to_have_text("Повторить")
    await expect(button).to_be_enabled()
    await page.context.set_offline(False)
    await button.click()
    await expect(page.locator("[data-reveal-phone] a")).to_have_attribute("href", f"tel:{NUMBER}")
    assert await _counts(point) == (1, 1)
    await page.goto(f"/account/points/{point}")
    await expect(page.locator("#storefront")).to_contain_text("— 2 раза")
    copy = page.locator("[data-copy-only]")
    await copy.click()
    await expect(copy).to_have_text("Скопировано")
    assert await page.evaluate("window.copiedUrl") == await copy.get_attribute("href")


async def _check_plain_form_and_limit(
    browser: Browser, page: Page, point: str, shop: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Первый показ без JS исчерпывает тестовый лимит на тот же IP.
    monkeypatch.setattr(
        phone_pages, "PHONE_REVEALS_PER_IP", InMemoryRateLimiter(max_attempts=1, window_seconds=60)
    )
    plain = await browser.new_page(java_script_enabled=False)
    await plain.goto(shop)
    await plain.locator("[data-reveal-phone] button").click()
    await expect(plain.locator('a[href^="tel:"]')).to_have_attribute("href", f"tel:{NUMBER}")
    assert await _counts(point) == (2, 1)

    await page.goto(shop)
    button = page.locator("[data-reveal-phone] button")
    async with page.expect_response(shop + "/phone") as result:
        await button.click()
    response = await result.value
    assert response.status == 429 and int(response.headers["retry-after"]) > 0
    await expect(button).to_have_text("Попробуйте через минуту")
    await expect(button).to_be_enabled()
    assert await _counts(point) == (2, 1)


async def _run_chrome(point: str, slug: str, product: str, monkeypatch: pytest.MonkeyPatch) -> None:
    async with live_site(monkeypatch) as origin, async_playwright() as playwright:
        browser = await playwright.chromium.launch(channel="chrome")
        try:
            page = await browser.new_page(base_url=origin, viewport={"width": 390, "height": 844})
            page.set_default_timeout(5000)
            shop = f"{origin}/{slug}"
            await _check_guest(page, point, shop, product)
            await _check_owner(page, point, shop)
            await _check_plain_form_and_limit(browser, page, point, shop, monkeypatch)
        finally:
            await browser.close()


def test_reveal_phone_in_chrome(monkeypatch: pytest.MonkeyPatch) -> None:
    # Закрыть TestClient и его пул БД до запуска цикла событий сервера.
    with TestClient(app, base_url="https://testserver") as client:
        point = seller_with_approved_trade_point(client)
        product = product_id_from(add_product(client, point))
        query("UPDATE products SET moderation_status='approved' WHERE id=:id", id=uuid.UUID(product))
        response = client.post(
            f"/account/points/{point}/phone",
            data={"csrf_token": csrf_token_from(client, "/account"), "phone": NUMBER},
            follow_redirects=False,
        )
        assert response.status_code == 303
        query("UPDATE trade_point_phones SET status='approved'")
    asyncio.run(_run_chrome(point, trade_point_slug(point), product, monkeypatch))
