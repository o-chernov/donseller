"""Chrome с JavaScript и без. Второй HTTP-сервер — локальный имитатор S3."""

import asyncio

import pytest
from browser_product_by_photo import _login
from browser_site import live_site
from direct_photos import Shop, build_shop
from direct_photos import direct_storage as direct_storage  # noqa: PLC0414 — фикстура pytest
from fastapi.testclient import TestClient
from playwright.async_api import Page, async_playwright, expect
from test_file_storage import cloud as cloud  # noqa: PLC0414 — фикстура pytest

from app.core.settings import settings
from app.main import app


async def _loaded(page: Page, photo: str) -> None:
    images = page.locator(f'img[src*="/published/photos/{photo}/"]')
    await expect(images.first).to_be_visible()
    await images.first.scroll_into_view_if_needed()
    await images.first.evaluate("image => image.decode()")
    assert await images.first.evaluate("image => image.naturalWidth > 0")


async def _run(shop: Shop, monkeypatch, enabled: bool) -> None:
    async with live_site(monkeypatch) as origin, async_playwright() as playwright:
        browser = await playwright.chromium.launch(channel="chrome")
        try:
            page = await browser.new_page(
                base_url=origin, viewport={"width": 390, "height": 844}, java_script_enabled=enabled,
            )
            page.set_default_timeout(7000)
            images = []
            errors = []
            page.on("request", lambda r: images.append(r.url) if r.resource_type == "image" else None)
            page.on("pageerror", lambda error: errors.append(str(error)))
            await page.goto("/" + shop.slug)
            for photo in (shop.photo, shop.avatar, shop.banner):
                await _loaded(page, photo)
            await page.goto(shop.page)
            await _loaded(page, shop.photo)
            large = f"{settings.PUBLIC_MEDIA_URL}/published/photos/{shop.photo}/large.webp"
            await expect(page.locator('meta[property="og:image"]')).to_have_attribute("content", large)
            await page.locator(f'a[data-photo-link][href="{large}"]').click()
            if enabled:
                await expect(page.locator(".pswp")).to_be_visible()
                await page.keyboard.press("Escape")
            else:
                await page.wait_for_url(large)
            await _login(page, "ivan@example.com")
            await page.goto(shop.account)
            await _loaded(page, shop.photo)
            await page.goto(f"{shop.account}/products/{shop.product}/edit")
            await _loaded(page, shop.photo)
            assert large in images
            assert not [url for url in images if "/media/public/" in url or "/account/media/" in url]
            assert not errors, errors
        finally:
            await browser.close()


@pytest.mark.parametrize("enabled", [True, False])
def test_browser_gets_published_bytes_from_storage(monkeypatch, direct_storage, enabled) -> None:
    with TestClient(app, base_url="https://testserver") as client:
        shop = build_shop(client, direct_storage)
    direct_storage.requests.clear()
    asyncio.run(_run(shop, monkeypatch, enabled))
    assert any("/published/photos/" in request.path for request in direct_storage.requests)
    for request in direct_storage.requests:
        # При открытии WebP отдельной страницей Chrome сам запрашивает значок домена.
        if not enabled and request.path == "/favicon.ico":
            assert request.method == "GET" and not {"authorization", "cookie"}.intersection(request.headers)
            continue
        assert request.method == "GET" and "/published/photos/" in request.path
        assert not {"referer", "authorization", "cookie"}.intersection(request.headers)
