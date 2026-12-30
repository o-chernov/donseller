"""Запуск из backend с Playwright и Chrome — pytest tests/browser_product_assistance.py."""

import asyncio
from datetime import UTC, datetime

import pytest
from browser_site import live_site
from conftest import GOOD_PASSWORD, query, sign_in_as
from fastapi.testclient import TestClient
from playwright.async_api import Page, async_playwright, expect

from app.core.database import worker_session
from app.main import app
from app.modules.product_by_photo.domain.usage import ProjectDailyUsage, find_project_usage


async def _check_layout(page: Page) -> None:
    plans = page.locator(".assistance__plan")
    await expect(plans).to_have_count(2)
    for width in (320, 390, 768, 1280):
        await page.set_viewport_size({"width": width, "height": 844})
        assert await page.evaluate("document.documentElement.scrollWidth <= innerWidth"), width
        first = await plans.first.bounding_box()
        second = await plans.last.bounding_box()
        assert first and second
        if width <= 390:
            assert first["y"] + first["height"] <= second["y"]
        if width == 1280:
            assert first["y"] == second["y"] and first["x"] < second["x"]
    await page.set_viewport_size({"width": 390, "height": 844})


async def _run_chrome(monkeypatch: pytest.MonkeyPatch) -> None:
    async with worker_session() as session:
        usage = await find_project_usage(session, datetime.now(UTC))
        session.add(ProjectDailyUsage(
            period_start=usage.period_start, fills_used=7, fills_reserved=3,
            descriptions_used=9, descriptions_reserved=3,
            transcriptions_used=1, transcriptions_reserved=1,
        ))
        await session.commit()
    async with live_site(monkeypatch) as origin, async_playwright() as playwright:
        browser = await playwright.chromium.launch(channel="chrome")
        try:
            page = await browser.new_page(base_url=origin)
            page.set_default_timeout(5000)
            await page.goto("/login")
            await page.locator("#email").fill("settings@example.com")
            await page.locator("#password").fill(GOOD_PASSWORD)
            await page.get_by_role("button", name="Войти").click()
            await page.wait_for_url("**/account/**")
            await page.goto("/account/catalog")
            await page.get_by_role("link", name="Настроить помощника").click()
            await expect(page.get_by_label("Включить помощника")).to_be_disabled()
            await page.locator("#provider").select_option("yandex_ai_studio")
            await page.get_by_role("button", name="Показать модели").click()
            await expect(page.locator("#model option")).to_have_text(["DeepSeek V4.1 Flash", "GLM 5.4"])
            await page.locator("#fallback_model").select_option("yandex_glm")
            await page.locator("#provider").select_option("deepseek")
            await page.get_by_role("button", name="Показать модели").click()
            await expect(page.locator("#model")).to_have_value("primary")
            await expect(page.locator("#fallback_model")).to_have_value("")
            await page.locator("#failure_threshold").fill("4")
            await page.locator("#failure_window_seconds").fill("120")
            await page.locator("#pause_seconds").fill("180")
            await _check_layout(page)
            await page.locator("#fills").fill("35")
            await page.locator("#descriptions").fill("40")
            await page.locator("#transcriptions").fill("10")
            await page.locator("#free_daily_fill_limit").fill("9")
            await page.locator("[name=free_voice_allowed]").check()
            await page.locator("#free_max_photos_with_voice").fill("0")
            await page.locator("#pro_max_photos").fill("3")
            await page.locator("#style").select_option("concise")
            await page.locator("#additional_instruction").fill("Сначала укажи размеры.")
            await page.get_by_role("button", name="Проверить изменения").click()
            await expect(page.locator(".assistance__instruction")).to_contain_text("Сначала укажи размеры.")
            await expect(page.locator(".assistance__plan").first).to_contain_text("Без фото")
            await expect(page.locator(".assistance__plan").first).to_contain_text(
                "Осталось заполнений — 9, из них с голосом — 8"
            )
            await expect(page.locator(".assistance__benefits")).to_contain_text("до 3 фото")
            await _check_layout(page)
            await page.get_by_role("button", name="Вернуться к правкам").click()
            await expect(page.locator("#pro_max_photos")).to_have_value("3")
            await page.get_by_role("button", name="Проверить изменения").click()
            await page.get_by_role("button", name="Сохранить изменения").click()
            await expect(page.get_by_role("status")).to_contain_text("Настройки сохранены")
            await page.reload()
            await expect(page.locator("#failure_threshold")).to_have_value("4")
            await expect(page.locator("#failure_window_seconds")).to_have_value("120")
            await expect(page.locator("#pause_seconds")).to_have_value("180")
            await expect(page.locator("[name=free_voice_allowed]")).to_be_checked()
            await expect(page.locator("#free_max_photos_with_voice")).to_have_value("0")
            await expect(page.locator(".assistance__usage dd")).to_have_text(
                ["7", "3", "25", "9", "3", "28", "1", "1", "8"]
            )
        finally:
            await browser.close()


def test_product_assistance_settings_in_chrome(monkeypatch: pytest.MonkeyPatch) -> None:
    with TestClient(app, base_url="https://testserver") as client:
        sign_in_as(client, "admin", "settings@example.com")
    asyncio.run(_run_chrome(monkeypatch))
    assert query("SELECT version, enabled FROM product_assistance_settings") == [
        {"version": 2, "enabled": False}
    ]
