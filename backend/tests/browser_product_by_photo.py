"""Явный запуск из backend с Playwright и Chrome — pytest tests/browser_product_by_photo.py.

Настоящие формы, загрузка, задание, временные копии в БД и обработчик. Вместо облака
выполняется локальный ProductDescriber, момент доставки события выбирает тест.
"""

import asyncio
import uuid
from dataclasses import replace
from decimal import Decimal
from urllib.parse import parse_qs

import pytest
from assistance_tariff import use_pro
from browser_site import live_site
from conftest import GOOD_PASSWORD, query, seller_with_approved_trade_point, sign_in_as, signed_in_user_id
from fastapi.testclient import TestClient
from photo_files import jpeg
from playwright.async_api import Page, async_playwright, expect

from app.core.file_storage import get_file_storage
from app.main import app
from app.modules.product_by_photo.dependencies import available_models
from app.modules.product_by_photo.domain.product_describer import (
    DescriptionRequest,
    DescriptionResult,
    MaterialSignal,
    MaterialStatus,
    ProductDescriber,
    ProductSuggestion,
    RiskReason,
    RiskSource,
)
from app.modules.product_by_photo.domain.settings import DescriptionModelKey
from app.modules.product_by_photo.features.process_job.service import process_job

NAME = "Лампа настольная"
DESCRIPTION = "Настольная лампа с коническим плафоном и круглым основанием."
SELLER_NAME = "Лампа для чтения"


class ExampleDescriber(ProductDescriber):
    def __init__(self, *, partial: bool = False, count: int = 1) -> None:
        self.partial = partial
        self.count = count
        self.calls = 0

    def suggest(self, request: DescriptionRequest) -> DescriptionResult:
        self.calls += 1
        assert request.details is None and len(request.photos) == self.count
        assert all(photo[8:12] == b"WEBP" for photo in request.photos)
        category = None if self.partial else next(c.id for c in request.categories if c.name == "Дом и быт")
        return DescriptionResult(MaterialStatus.CLEAR, (), ProductSuggestion(NAME, category, DESCRIPTION))


async def _deliver(job_id: str, *, partial: bool = False, count: int = 1) -> None:
    fake = ExampleDescriber(partial=partial, count=count)
    await asyncio.to_thread(
        process_job, uuid.UUID(job_id), get_describer=lambda key: fake,
        read_file=get_file_storage().read,
    )
    assert fake.calls == 1


async def _start(page: Page) -> str:
    async with page.expect_response("**/product-by-photo/suggestions") as reply:
        await page.locator("[data-fill]").click()
    response = await reply.value
    assert response.status == 202
    receipt = await response.json()
    await expect(page.locator("[data-fill]")).to_be_disabled()
    return receipt["job_id"]


async def _upload(page: Page, count: int = 1) -> None:
    files = [
        {"name": f"lamp-{index}.jpg", "mimeType": "image/jpeg", "buffer": jpeg(800 + index * 10, 600)}
        for index in range(count)
    ]
    await page.locator("[data-photo-input][multiple]").set_input_files(files)
    await expect(page.locator("[data-photo-id]:enabled")).to_have_count(count)


async def _layout(page: Page) -> None:
    for width in (320, 390, 430, 768, 1280):
        await page.set_viewport_size({"width": width, "height": 844})
        assert await page.evaluate("document.documentElement.scrollWidth <= innerWidth"), width
        assert await page.locator("[data-fill]").evaluate("node => node.offsetHeight >= 48")
        if await page.locator("[data-choices]").is_visible():
            tiles = await page.locator("[data-choices] button").evaluate_all(
                "buttons => buttons.map(b => [b.offsetTop, b.offsetWidth, b.offsetHeight])"
            )
            assert len({tile[0] for tile in tiles}) == 1, (width, tiles)
            assert all(min(tile[1:]) >= 44 for tile in tiles)
    await page.set_viewport_size({"width": 320, "height": 844})
    large_text = await page.add_style_tag(content="""
        .photo-assistant, .suggested-field__label { font-size: 21px; }
        .photo-assistant__title { font-size: 24px; }
        .suggested-field__option { font-size: 22.5px; }
    """)
    assert await page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    await large_text.evaluate("node => node.remove()")
    await page.set_viewport_size({"width": 390, "height": 844})


async def _ordinary_path(page: Page, path: str) -> None:
    posts = []
    page.on("request", lambda request: posts.append(request) if request.url.endswith("/suggestions") else None)
    await page.goto(path)
    await expect(page.locator("[data-fill]")).to_be_visible()
    await expect(page.locator("[data-fill]")).to_be_disabled()
    await expect(page.locator("[data-selection]")).to_have_text("Добавьте фото товара")
    await expect(page.locator("[data-benefits] summary")).to_contain_text("до 5 фото")
    await page.locator("[data-benefits] summary").click()
    await expect(page.locator("[data-benefits] p")).to_be_visible()
    await page.locator("[data-benefits] summary").click()
    await _upload(page)
    await expect(page.locator("[data-fill]")).to_be_enabled()
    assert not posts
    await page.locator("#price").fill("950")
    await page.locator("#brand").fill("Мастерская")
    job = await _start(page)
    assert len(posts) == 1
    await expect(page.locator("[data-fill]")).to_have_text("Готовим подсказку…")
    await expect(page.locator("[data-assistant-status]")).to_contain_text("вручную")
    await expect(page.locator("#name")).to_be_editable()
    await expect(page.get_by_role("button", name="Отправить на проверку")).to_be_enabled()
    await _deliver(job)
    await expect(page.locator("#name")).to_have_value(NAME)
    await expect(page.locator("#description")).to_have_value(DESCRIPTION)
    assert await page.locator("#category_id").input_value()
    await expect(page.locator(".suggested-field__label")).to_have_count(3)
    await expect(page.locator("[data-remaining-label]")).to_have_text("Осталось сегодня — 9")
    await expect(page.locator("#price")).to_have_value("950")
    await expect(page.locator("#brand")).to_have_value("Мастерская")
    assert not await asyncio.to_thread(query, "SELECT id FROM products")
    await _layout(page)
    await page.locator("#name").fill(SELLER_NAME)
    await expect(page.locator(".suggested-field__label")).to_have_count(2)
    async with page.expect_request(lambda req: req.method == "POST" and req.url.endswith(path)) as sent:
        await page.get_by_role("button", name="Отправить на проверку").click()
    fields = parse_qs((await sent.value).post_data)
    assert not {"request_key", "settings_version", "action_token", "recording"} & fields.keys()
    assert fields["name"] == [SELLER_NAME] and len(fields["photo_ids"]) == 1
    await page.wait_for_url("**?notice=product_created#product-*")
    saved, = await asyncio.to_thread(
        query, "SELECT name, description, price, brand, moderation_status FROM products"
    )
    assert saved == {
        "name": SELLER_NAME, "description": DESCRIPTION, "price": Decimal(950),
        "brand": "Мастерская", "moderation_status": "pending",
    }


async def _edits_and_undo(page: Page, path: str) -> None:
    await page.goto(path)
    await _upload(page, 2)
    ids = await page.locator("[data-photo-id]").evaluate_all("nodes => nodes.map(n => n.value)")
    choose = page.get_by_role("button", name="Выбрать фото")
    await choose.press("Enter")
    await page.locator("[data-choices] button").last.press("Space")
    await expect(choose).to_be_focused()
    assert ids == await page.locator("[data-photo-id]").evaluate_all("nodes => nodes.map(n => n.value)")
    await page.locator("#name").fill("Мой черновик")
    job = await _start(page)
    photo, = await asyncio.to_thread(
        query, "SELECT photo_id FROM product_assistance_job_photos WHERE job_id=:id", id=uuid.UUID(job)
    )
    assert str(photo["photo_id"]) == ids[1]
    await page.locator("#description").fill("Сначала написал, потом стёр")
    await page.locator("#description").fill("")
    await _deliver(job)
    await expect(page.locator(".suggested-field__option")).to_have_count(2)
    await expect(page.locator("#name")).to_have_value("Мой черновик")
    await expect(page.locator("#description")).to_have_value("")
    await expect(page.locator(".suggested-field__label")).to_have_count(1)
    await page.locator("#name").fill("Правка перед заменой")
    await page.get_by_role("button", name="Заменить поле «Название»").click()
    await page.get_by_role("button", name="Заменить поле «Описание»").click()
    await expect(page.locator("#name")).to_have_value(NAME)
    await page.locator("#description").fill("Своё описание с подробностями")
    await page.locator("[data-undo]").click()
    await expect(page.locator("#name")).to_have_value("Правка перед заменой")
    await expect(page.locator("#name")).to_have_attribute("aria-describedby", "name-hint")
    await expect(page.locator("#description")).to_have_value("Своё описание с подробностями")
    await expect(page.locator("#category_id")).to_have_value("")
    await expect(page.locator(".suggested-field__label")).to_have_count(0)
    await expect(page.locator("[data-repeat-warning]")).to_be_visible()
    await page.locator("#name").fill("")
    job = await _start(page)
    await _deliver(job, partial=True)
    await expect(page.locator("#name")).to_have_value(NAME)
    await expect(page.locator("[data-assistant-status]")).to_contain_text("вручную — категория")
    await expect(page.locator("#description")).to_have_value("Своё описание с подробностями")
    await page.locator("#name").fill("Правка после второй попытки")
    await expect(page.locator("[data-undo]")).to_be_hidden()


async def _repeat_suggestion(page: Page, path: str) -> None:
    await page.goto(path)
    await _upload(page)
    await _deliver(await _start(page))
    await expect(page.locator("#name")).to_have_value(NAME)
    await _deliver(await _start(page))
    await expect(page.locator("[data-assistant-status]")).to_contain_text("совпадают")
    await expect(page.locator(".suggested-field__label")).to_have_count(3)
    await expect(page.locator("#name")).to_have_attribute("aria-describedby", "name-hint name-suggestion")

    class NewTitle(ExampleDescriber):
        def suggest(self, request: DescriptionRequest) -> DescriptionResult:
            result = super().suggest(request)
            return replace(result, product=replace(result.product, name="Настольный светильник"))

    job = await _start(page)
    await asyncio.to_thread(
        process_job, uuid.UUID(job), get_describer=lambda key: NewTitle(), read_file=get_file_storage().read
    )
    await expect(page.locator(".suggested-field__option")).to_have_count(1)
    await expect(page.locator(".suggested-field__label")).to_have_count(3)
    await expect(page.locator("[data-undo]")).to_be_visible()
    await expect(page.locator("#name")).to_have_value(NAME)
    await page.get_by_role("button", name="Заменить поле «Название»").click()
    await expect(page.locator("#name")).to_have_value("Настольный светильник")
    await page.locator("#description").fill("Ручная правка после повторного заполнения")
    await page.locator("[data-undo]").press("Enter")
    await expect(page.locator("#name")).to_have_value(NAME)
    await expect(page.locator(".suggested-field__label")).to_have_count(2)
    await page.locator("[data-undo]").press("Enter")
    for field in ("name", "category_id"):
        await expect(page.locator("#" + field)).to_have_value("")
    await expect(page.locator("#description")).to_have_value("Ручная правка после повторного заполнения")


async def _network_retries(page: Page, path: str, *, count: int = 1) -> None:
    """Сервер принял POST, но потеряны квитанция, а затем и первый ответ опроса."""
    usage = "SELECT used, reserved FROM product_assistance_seller_usage"
    before, = await asyncio.to_thread(query, usage)
    await page.goto(path)
    await _upload(page, count)
    accepted = []

    async def lose_receipt(route):
        response = await route.fetch()
        accepted.append((await response.json())["job_id"])
        await route.abort()

    button = page.locator("[data-fill]")
    await page.route("**/product-by-photo/suggestions", lose_receipt, times=1)
    await button.click()
    await expect(button).to_have_text("Повторить запрос")
    await page.locator("#name").fill("Своё название")
    await page.route("**/product-by-photo/jobs/*", lambda route: route.abort(), times=1)
    async with page.expect_response("**/product-by-photo/suggestions") as reply:
        await button.click()
    assert accepted == [(await (await reply.value).json())["job_id"]]
    await expect(button).to_have_text("Проверить результат")
    await _deliver(accepted[0], count=count)
    await button.click()
    await expect(page.locator("#description")).to_have_value(DESCRIPTION)
    await expect(page.locator("#name")).to_have_value("Своё название")
    after, = await asyncio.to_thread(query, usage)
    assert after == {"used": before["used"] + 1, "reserved": 0}


async def _risk_keeps_manual_input(page: Page, path: str) -> None:
    class Risk(ProductDescriber):
        def suggest(self, request: DescriptionRequest) -> DescriptionResult:
            signal = MaterialSignal(RiskReason.DOCUMENT, RiskSource.PHOTO, 1)
            return DescriptionResult(MaterialStatus.RISK, (signal,), None)

    await page.goto(path)
    await expect(page.locator("[data-recipient-label]")).to_contain_text("проверки на личные данные")
    await _upload(page)
    await page.locator("#name").fill(SELLER_NAME)
    count = await page.locator("[data-remaining-label]").inner_text()
    job = await _start(page)
    await asyncio.to_thread(
        process_job, uuid.UUID(job), get_describer=lambda route: Risk(), read_file=get_file_storage().read,
    )
    await expect(page.locator("[data-assistant-status]")).to_contain_text("На фото №1 из выбранных")
    await expect(page.locator("#name")).to_have_value(SELLER_NAME)
    await expect(page.locator("#description")).to_have_value("")
    await expect(page.locator("[data-remaining-label]")).to_have_text(count)
    await expect(page.locator("[data-fill]")).to_be_enabled()
    # Новое действие с тем же файлом получает номер прямо в отказе API.
    async with page.expect_response("**/product-by-photo/suggestions") as reply:
        await page.locator("[data-fill]").click()
    assert (await reply.value).status == 422
    await expect(page.locator("[data-fill]")).to_be_enabled()
    await expect(page.locator("[data-assistant-status]")).to_contain_text("На фото №1 из выбранных")
    await expect(page.locator("#name")).to_have_value(SELLER_NAME)
    await expect(page.locator("[data-remaining-label]")).to_have_text(count)
    await expect(page.get_by_role("button", name="Отправить на проверку")).to_be_enabled()
    await _layout(page)


async def _change_and_submit(page: Page, path: str) -> None:
    await page.goto(path)
    await _upload(page, 2)
    first = await _start(page)
    await page.locator("[data-photo-remove]").first.click()
    await expect(page.locator("[data-assistant-status]")).to_contain_text("Выбор фото изменился")
    await _deliver(first)
    await expect(page.locator("#name")).to_have_value("")
    second = await _start(page)
    name = "Светильник для рабочего стола"
    description = "Продавец заполнил карточку самостоятельно, пока ждал подсказку."
    await page.locator("#name").fill(name)
    await page.locator("#description").fill(description)
    await page.locator("#price").fill("1050")
    await page.locator("#category_id").select_option(index=1)
    await page.get_by_role("button", name="Отправить на проверку").click()
    await page.wait_for_url("**?notice=product_created#product-*")
    await _deliver(second)
    saved, = await asyncio.to_thread(
        query, "SELECT description, moderation_status FROM products WHERE name=:name", name=name,
    )
    assert saved == {"description": description, "moderation_status": "pending"}


async def _changed_conditions(page: Page, path: str) -> None:
    await page.goto(path)
    await _upload(page)
    await page.locator("#price").fill("1180")
    button = page.locator("[data-fill]")
    status = page.locator("[data-assistant-status]")
    block = page.locator("[data-product-by-photo]")
    await block.evaluate("node => node.dataset.actionToken = 'expired'")
    await button.click()
    await expect(button).to_have_text("Обновить доступ")
    await button.click()
    await expect(status).to_contain_text("Доступ обновлён")
    await block.evaluate("node => node.closest('form').elements.csrf_token.value = 'expired'")
    await button.click()
    await expect(button).to_have_text("Обновить доступ")
    await button.click()
    await expect(status).to_contain_text("Доступ обновлён")
    await asyncio.to_thread(query, "UPDATE product_assistance_policies SET max_photos=3 WHERE tariff='pro'")
    await asyncio.to_thread(query, "UPDATE product_assistance_settings SET version=version+1")
    await button.click()
    await expect(status).to_contain_text("Условия изменились")
    await expect(page.locator("[data-benefits] summary")).to_contain_text("до 3 фото")
    await _deliver(await _start(page))
    await expect(page.locator("#name")).to_have_value(NAME)
    await expect(page.locator("#price")).to_have_value("1180")
    await asyncio.to_thread(query, "UPDATE product_assistance_policies SET daily_fill_limit=1")
    await page.goto(path)
    await expect(page.locator("[data-remaining-label]")).to_contain_text("Лимит исчерпан")
    await expect(page.locator("[data-remaining-label]")).to_contain_text("МСК")
    await expect(page.locator("#name")).to_be_editable()
    await asyncio.to_thread(query, "UPDATE product_assistance_settings SET enabled=false")
    await page.goto(path)
    await expect(block).to_have_count(0)
    await expect(page.locator("#name")).to_be_editable()


async def _login(page: Page, email: str) -> None:
    await page.goto("/login")
    await page.locator("#email").fill(email)
    await page.locator("#password").fill(GOOD_PASSWORD)
    await page.get_by_role("button", name="Войти").click()
    await page.wait_for_url("**/account/**")


async def _known_outage(page: Page, path: str) -> None:
    await asyncio.to_thread(
        query, "INSERT INTO product_assistance_health (scope, failures, reason, retry_at) "
        "VALUES ('model:primary', '{}', 'technical', now() + interval '1 minute')",
    )
    await page.goto(path)
    await page.locator("#price").fill("780")
    await expect(page.locator("[data-assistant-pause]")).to_be_visible()
    await expect(page.locator("[data-fill]")).to_be_hidden()
    await asyncio.to_thread(query, "DELETE FROM product_assistance_health")
    await page.locator("[data-check-assistant]").click()
    await expect(page.locator("[data-fill]")).to_be_visible()
    await expect(page.locator("#price")).to_have_value("780")
    assert not await asyncio.to_thread(query, "SELECT id FROM product_assistance_jobs")


async def _run_chrome(point: str, monkeypatch: pytest.MonkeyPatch) -> None:
    path = f"/account/points/{point}/products/new"
    async with live_site(monkeypatch) as origin, async_playwright() as playwright:
        browser = await playwright.chromium.launch(channel="chrome")
        try:
            page = await browser.new_page(base_url=origin, viewport={"width": 390, "height": 844})
            page.set_default_timeout(10000)
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            await _login(page, "ivan@example.com")
            plain = await browser.new_context(
                base_url=origin, java_script_enabled=False, storage_state=await page.context.storage_state()
            )
            no_js = await plain.new_page()
            await no_js.goto(path)
            await expect(no_js.locator("[data-product-by-photo]")).to_be_hidden()
            await expect(no_js.locator("#name")).to_be_editable()
            await plain.close()
            await _known_outage(page, path)
            await _ordinary_path(page, path)
            await _risk_keeps_manual_input(page, path)
            await _edits_and_undo(page, path)
            await _repeat_suggestion(page, path)
            await _network_retries(page, path)
            await _change_and_submit(page, path)
            await _changed_conditions(page, path)
            assert not errors, errors
        finally:
            await browser.close()


def test_product_by_photo_in_chrome(monkeypatch: pytest.MonkeyPatch) -> None:
    ready = replace(available_models(), ready=frozenset({DescriptionModelKey.PRIMARY}))
    monkeypatch.setitem(app.dependency_overrides, available_models, lambda: ready)
    with TestClient(app, base_url="https://testserver") as client:
        point = seller_with_approved_trade_point(client)
        query("UPDATE product_assistance_settings SET enabled=true, fills=15, descriptions=20")
        query("UPDATE product_assistance_policies SET daily_fill_limit=10")
    asyncio.run(_run_chrome(point, monkeypatch))


async def _save_limit(admin: Page, limit: int) -> None:
    await admin.goto("/account/catalog/product-by-photo")
    await admin.locator("#pro_max_photos").fill(str(limit))
    await admin.get_by_role("button", name="Проверить изменения").click()
    await admin.get_by_role("button", name="Сохранить изменения").click()
    await expect(admin.get_by_role("status")).to_contain_text("Настройки сохранены")


async def _lower_limit(admin: Page, seller: Page, limit: int, selected: int) -> None:
    """Администратор меняет условия, пока продавец работает в своей вкладке."""
    await _save_limit(admin, limit)
    button = seller.locator("[data-fill]")
    async with seller.expect_response("**/product-by-photo/suggestions") as reply:
        await button.click()
    assert (await reply.value).status == 409
    await expect(seller.locator("[data-assistant-status]")).to_contain_text("Условия изменились")
    await expect(seller.locator("[data-choices] [aria-pressed=true]")).to_have_count(selected)
    await expect(button).to_be_disabled()
    await expect(seller.locator("#price")).to_have_value("1650")
    await expect(seller.locator("[data-photo-id]:enabled")).to_have_count(5)


async def _angles(page: Page, admin: Page, path: str) -> None:
    await page.goto(path)
    await expect(page.locator("[data-benefits]")).to_have_count(0)
    await _upload(page, 5)
    await page.locator("#price").fill("1650")
    selection = page.locator("[data-selection]")
    await expect(selection).to_have_text("Для ИИ выбрано 5 из 5")
    await page.locator("[data-choose-photos]").click()
    choices = page.locator("[data-choices] button")
    await expect(choices).to_have_count(5)
    await _layout(page)
    first = await _start(page)
    await page.locator("[data-photo-make-main]").last.click()
    await expect(page.locator("[data-assistant-status]")).to_contain_text("Выбор фото изменился")
    await _deliver(first, count=5)
    await expect(page.locator("#name")).to_have_value("")
    ids = await page.locator("[data-photo-id]").evaluate_all("nodes => nodes.map(n => n.value)")

    await _lower_limit(admin, page, 2, 5)
    await choices.first.press("Space")
    await expect(choices.nth(1)).to_be_focused()
    for index in range(1, 5):
        await choices.nth(index).click()
    await expect(page.locator("[data-fill]")).to_be_disabled()
    await page.locator("[data-choose-photos]").click()
    await expect(page.locator("[data-selection-hint]")).to_have_text("Выберите хотя бы одно фото.")
    await expect(page.locator("[data-selection-hint]")).to_be_visible()
    await page.locator("[data-choose-photos]").click()
    await choices.nth(3).press("Space")
    await choices.nth(1).press("Enter")
    await expect(choices.first).to_be_disabled()
    await expect(selection).to_contain_text("2 из 5 · №2, 4")
    await page.locator("[data-choose-photos]").click()
    job = await _start(page)
    rows = await asyncio.to_thread(
        query, "SELECT photo_id FROM product_assistance_job_photos WHERE job_id=:job ORDER BY position",
        job=uuid.UUID(job),
    )
    assert [str(row["photo_id"]) for row in rows] == [ids[1], ids[3]]
    await _deliver(job, count=2)
    await expect(page.locator("#name")).to_have_value(NAME)
    await expect(page.locator("[data-remaining-label]")).to_have_text("Осталось сегодня — 8")

    await _lower_limit(admin, page, 1, 2)
    await choices.nth(3).click()
    await expect(selection).to_contain_text("1 из 5 · №4")
    await expect(page.locator("[data-fill]")).to_be_enabled()
    await page.get_by_role("button", name="Отправить на проверку").click()
    await page.wait_for_url("**?notice=product_created#product-*")
    saved = await asyncio.to_thread(query, "SELECT photo_id FROM product_photos ORDER BY position")
    assert [str(row["photo_id"]) for row in saved] == ids
    usage, = await asyncio.to_thread(query, "SELECT used, reserved FROM product_assistance_seller_usage")
    assert usage == {"used": 2, "reserved": 0}

    await _save_limit(admin, 2)
    await _network_retries(page, path, count=2)
    await page.goto(path)
    await _upload(page, 4)
    await expect(selection).to_contain_text("2 из 4 · №1, 2")
    pending = await _start(page)
    # Удаление постороннего ракурса не мешает заданию, выбранного — прекращает ожидание.
    await page.locator("[data-photo-remove]").last.click()
    await expect(page.locator("[data-fill]")).to_have_text("Готовим подсказку…")
    await page.locator("[data-photo-remove]").first.click()
    await expect(page.locator("[data-assistant-status]")).to_contain_text("Выбор фото изменился")
    await _deliver(pending, count=2)
    await expect(page.locator("#name")).to_have_value("")


async def _run_angles(point: str, monkeypatch: pytest.MonkeyPatch) -> None:
    async with live_site(monkeypatch) as origin, async_playwright() as playwright:
        browser = await playwright.chromium.launch(channel="chrome")
        try:
            page = await browser.new_page(base_url=origin, viewport={"width": 390, "height": 844})
            admin = await browser.new_page(base_url=origin)
            errors = []
            for tab in (page, admin):
                tab.set_default_timeout(10000)
                tab.on("pageerror", lambda error: errors.append(str(error)))
            await _login(page, "ivan@example.com")
            await _login(admin, "settings@example.com")
            await _angles(page, admin, f"/account/points/{point}/products/new")
            assert not errors, errors
        finally:
            await browser.close()


def test_multiple_angles_in_chrome(monkeypatch: pytest.MonkeyPatch) -> None:
    ready = replace(available_models(), ready=frozenset({DescriptionModelKey.PRIMARY}))
    monkeypatch.setitem(app.dependency_overrides, available_models, lambda: ready)
    with TestClient(app, base_url="https://testserver") as client:
        point = seller_with_approved_trade_point(client)
        use_pro(monkeypatch, signed_in_user_id())
        client.cookies.clear()
        sign_in_as(client, "admin", "settings@example.com")
        query("UPDATE product_assistance_settings SET enabled=true, fills=15, descriptions=20")
        query("UPDATE product_assistance_policies SET daily_fill_limit=10, voice_allowed=false")
    asyncio.run(_run_angles(point, monkeypatch))
