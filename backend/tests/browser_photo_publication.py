"""Явный запуск с Chrome. Локальная очередь, только синтетическое фото."""

import asyncio
import uuid

import pytest
from browser_product_by_photo import _login
from browser_site import live_site
from conftest import query, trade_point_slug
from fastapi.testclient import TestClient
from playwright.async_api import async_playwright, expect
from test_photo_publication import _approved

from app.main import app
from app.modules.catalog.features.publish_photo.service import publish_photo


async def _check_in_chrome(monkeypatch, point: str, product: str, photo: str, slug: str) -> None:
    async with live_site(monkeypatch) as origin, async_playwright() as playwright:
        browser = await playwright.chromium.launch(channel="chrome")
        try:
            mobile = {"width": 390, "height": 844}
            seller = await browser.new_page(base_url=origin, viewport=mobile)
            await _login(seller, "ivan@example.com")
            await seller.goto(f"/account/points/{point}")
            await expect(seller.get_by_text("Одобрено, публикуем фотографии.")).to_be_visible()
            retry = seller.get_by_role("button", name="Повторить сейчас")
            await retry.click()
            await expect(retry).to_have_count(0)
            await publish_photo(uuid.UUID(photo))
            buyer = await browser.new_page(base_url=origin, viewport=mobile)
            path = f"/{slug}/products/{product}"
            response = await buyer.goto(path)
            assert response.status == 200
            await expect(buyer.locator(f'img[src*="{photo}"]').first).to_be_visible()
            await seller.reload()
            await expect(seller.get_by_text("Одобрено, публикуем фотографии.")).to_have_count(0)

            admin = await browser.new_page(base_url=origin, viewport=mobile, java_script_enabled=False)
            await _login(admin, "boss@example.com")
            mark = "UPDATE photos SET review_requested_at=now() WHERE id=:id"
            await asyncio.to_thread(query, mark, id=uuid.UUID(photo))
            await admin.goto("/account/moderation")
            warning = admin.get_by_role("heading", name="Проверить фото после одобрения")
            await expect(warning).to_be_visible()
            await expect(admin.locator(f'img[src*="{photo}"]').first).to_be_visible()
            assert await admin.evaluate("document.documentElement.scrollWidth <= innerWidth")
            await admin.get_by_role("button", name="Фото проверено, риска нет").click()
            await expect(warning).to_have_count(0)
            await expect(admin.get_by_text("Отметка снята.", exact=False)).to_be_visible()
            assert (await buyer.reload()).status == 200
            await asyncio.to_thread(query, mark, id=uuid.UUID(photo))
            await admin.reload()
            await expect(warning).to_be_visible()
            await admin.get_by_role("button", name="Изъять фото").click()
            dialog = admin.get_by_role("dialog", name="Изъять фото во всех размещениях?")
            await dialog.locator('[name="photo_id"]').fill(photo)
            await dialog.get_by_role("button", name="Изъять и удалить копии").click()
            await expect(admin.get_by_text("Фото скрыто на сайте.", exact=False)).to_be_visible()
            await expect(warning).to_have_count(0)
            response = await buyer.reload()
            assert response.status == 404
            await publish_photo(uuid.UUID(photo))
            await seller.reload()
            await expect(seller.get_by_text("Фотография изъята.", exact=False)).to_be_visible()
            await expect(seller.locator(f'img[src*="{photo}"]')).to_have_count(0)
        finally:
            await browser.close()


def test_publication_retry_and_withdrawal_in_chrome(monkeypatch: pytest.MonkeyPatch) -> None:
    with TestClient(app, base_url="https://testserver") as client:
        point, product, photo = _approved(client)
        slug = trade_point_slug(point)
        query("UPDATE photo_publications SET failures=1, next_attempt_at=now()+interval '10 minutes'")
    asyncio.run(_check_in_chrome(monkeypatch, point, product, photo, slug))
