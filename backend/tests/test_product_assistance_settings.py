"""Редактор условий и чтение актуальных прав. Внешних исполнителей здесь нет."""

import asyncio
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from urllib.parse import urlencode

import pytest
from conftest import (
    csrf_token_from,
    find_input,
    parse_page,
    query,
    sign_in_as,
    signed_in_user_id,
)
from fastapi.testclient import TestClient

from app.core.database import worker_session
from app.main import app
from app.modules.management_app.features.configure_product_by_photo.service import load_settings, save_settings
from app.modules.product_by_photo.dependencies import available_models
from app.modules.product_by_photo.domain.access import assistance_form
from app.modules.product_by_photo.domain.errors import SettingsChanged
from app.modules.product_by_photo.domain.settings import DescriptionModelKey, find_settings
from app.modules.product_by_photo.domain.usage import (
    ProjectDailyUsage,
    SellerDailyUsage,
    find_project_usage,
    find_seller_usage,
)
from app.modules.tariffs.domain.tariff import TARIFF_LIMITS, SellerTariff, Tariff

PATH = "/account/catalog/product-by-photo"


def _form(client: TestClient, **changes: str) -> dict[str, str]:
    form = {
        "action": "preview", "csrf_token": csrf_token_from(client, PATH), "version": "1",
        "fills": "50", "descriptions": "60", "transcriptions": "10",
        "provider": "deepseek", "fallback_model": "",
        "failure_threshold": "2", "failure_window_seconds": "60", "pause_seconds": "60",
        "model": "primary", "quality": "standard", "style": "concise", "target_length": "240",
        "additional_instruction": "Сначала укажи размеры, если они известны.",
        "free_photo_allowed": "1", "free_max_photos": "1", "free_max_photos_with_voice": "1",
        "free_daily_fill_limit": "4", "pro_photo_allowed": "1", "pro_max_photos": "5",
        "pro_voice_allowed": "1", "pro_max_photos_with_voice": "2", "pro_daily_fill_limit": "10",
    }
    return {**form, **changes}


def _preview(client: TestClient, form: dict[str, str]) -> tuple[str, dict[str, str]]:
    response = client.post(PATH, data=form, follow_redirects=False)
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    token = find_input(parse_page(response.text), "confirmation")["value"]
    assert token
    return response.text, {"action": "save", "csrf_token": form["csrf_token"], "confirmation": token}


def _version() -> int:
    return query("SELECT version FROM product_assistance_settings")[0]["version"]


@pytest.mark.parametrize("role", [None, "seller", "buyer"])
def test_settings_are_admin_only(client: TestClient, role: str | None) -> None:
    if role:
        sign_in_as(client, role)
    for response in (
        client.get(PATH, follow_redirects=False),
        client.post(PATH, data={"action": "save"}, follow_redirects=False),
    ):
        assert response.status_code == 303
        assert response.headers["location"] == ("/account" if role else "/login")
    assert _version() == 1


def test_admin_can_switch_off_after_rollback_to_build_without_clients(client: TestClient) -> None:
    sign_in_as(client, "admin")
    query("UPDATE product_assistance_settings SET enabled=true")
    # Администратор мог обновить открытую после сохранения вкладку уже после отката.
    page = client.get(f"{PATH}?notice=saved")
    assert "Обработка недоступна" in page.text
    assert "Помощник включён" not in page.text
    assert "disabled" not in find_input(parse_page(page.text), "enabled")
    _, save = _preview(client, _form(client))
    assert client.post(PATH, data=save, follow_redirects=False).status_code == 303
    assert not query("SELECT id FROM product_assistance_settings WHERE enabled")


def test_preview_edit_and_confirm_one_revision(client: TestClient) -> None:
    sign_in_as(client, "admin")
    assert f'href="{PATH}"' in client.get("/account/catalog").text
    response = client.get(PATH)
    assert response.headers["cache-control"] == "no-store"
    page = parse_page(response.text)
    assert "disabled" in find_input(page, "enabled")
    assert "checked" not in find_input(page, "free_voice_allowed")
    assert "checked" in find_input(page, "pro_voice_allowed")
    assert find_input(page, "pro_max_photos")["value"] == "5"
    assert find_input(page, "pro_max_photos_with_voice")["value"] == "2"
    assert find_input(page, "fills")["value"] == "0"

    form = _form(client, free_voice_allowed="1", additional_instruction="  <script>1</script>  ")
    html, save = _preview(client, form)
    assert "Базовый · Объяснить голосом" in html and "Выключено →" in html
    assert "Пиши короткими фразами" in html and "ориентир — 240" in html
    assert "&lt;script&gt;1&lt;/script&gt;" in html and "<script>1</script>" not in html
    assert "Цена остаётся за продавцом" in html
    edit = client.post(PATH, data={**save, "action": "edit"})
    assert find_input(parse_page(edit.text), "target_length")["value"] == "240"
    assert _version() == 1
    assert not query("SELECT * FROM product_assistance_project_usage")
    response = client.post(PATH, data=save, follow_redirects=False)
    assert response.status_code == 303 and response.headers["location"] == PATH + "?notice=saved"
    assert "Настройки сохранены" in client.get(response.headers["location"]).text
    settings = query("SELECT * FROM product_assistance_settings")[0]
    assert settings["version"] == 2 and not settings["enabled"]
    assert settings["additional_instruction"] == "<script>1</script>"
    assert settings["style"] == "concise" and settings["fills"] == 50
    policies = query("SELECT * FROM product_assistance_policies ORDER BY tariff")
    assert [row["daily_fill_limit"] for row in policies] == [4, 10]
    assert all(row["voice_allowed"] for row in policies)
    assert client.post(PATH, data=save).status_code == 409


def test_admin_cannot_bypass_preview_or_launch_unconnected_processing(client: TestClient) -> None:
    sign_in_as(client, "admin")
    form = _form(client)
    _, save = _preview(client, form)
    for body in (form, save):
        assert client.post(PATH, data={**body, "csrf_token": ""}).status_code == 403
    for changes, reason in [
        ({"enabled": "1"}, "Обработка пока не подключена"),
        ({"model": "other"}, "Выберите доступный вариант"),
        ({"quality": "other"}, "Выберите доступный вариант"),
        ({"failure_threshold": "0"}, "от 1 до 100"),
        ({"failure_window_seconds": "86401"}, "от 1 до 86400"),
        ({"pause_seconds": "0"}, "от 1 до 86400"),
        ({"provider": "yandex_ai_studio"}, "Выберите доступный вариант"),
        ({"fallback_model": "primary"}, "Выберите доступный вариант"),
        ({"fallback_model": "yandex_glm"}, "Выберите доступный вариант"),
        ({"style": "other"}, "Выберите доступный вариант"),
        ({"free_max_photos": "6"}, "от 1 до 5"),
        ({"pro_max_photos_with_voice": "6"}, "от 0 до 5"),
        ({"fills": "2147483648"}, "от 0 до 2147483647"),
        ({"descriptions": "1.5"}, "Введите целое"),
        ({"target_length": "19"}, "от 20 до 3000"),
        ({"additional_instruction": "x" * 501}, "до 500 символов"),
        ({"pro_voice_allowed": "yes"}, "Выберите доступный вариант"),
        ({"other_voice_allowed": "1"}, "Проверьте состав формы"),
        ({"base_url": "test"}, "Проверьте состав формы"),
        ({"action": "save"}, "Проверьте состав формы"),
    ]:
        invalid = client.post(PATH, data={**form, **changes})
        assert invalid.status_code == 400 and reason in invalid.text
        assert 'name="confirmation"' not in invalid.text
    duplicate = client.post(
        PATH, content=urlencode(form) + "&fills=2",
        headers={"content-type": "application/x-www-form-urlencoded"},
    )
    assert duplicate.status_code == 400
    assert client.post(PATH, data={**save, "confirmation": "invalid"}).status_code == 400
    assert client.post(PATH, data={**save, "pro_max_photos": "3"}).status_code == 400
    assert _version() == 1


def test_switch_provider_and_failure_policy_without_restart(client: TestClient) -> None:
    sign_in_as(client, "admin")
    assert "Голос обрабатывает DeepSeek напрямую" in client.get(PATH).text
    form = _form(client, provider="yandex_ai_studio", pro_voice_allowed="", failure_threshold="3",
                 failure_window_seconds="75", pause_seconds="105")
    response = client.post(PATH, data={**form, "action": "provider"})
    assert 'value="yandex_flash" selected' in response.text
    assert "Голос обрабатывает" not in response.text and "Yandex AI Studio · Россия" in response.text
    assert 'value="primary"' not in response.text
    assert _version() == 1
    preview, save = _preview(client, {**form, "model": "yandex_flash", "fallback_model": "yandex_glm"})
    assert "DeepSeek V4.1 Flash" in preview and "GLM 5.4" in preview
    assert "YANDEX_AI" not in preview
    assert client.post(PATH, data=save, follow_redirects=False).status_code == 303
    saved, = query("SELECT * FROM product_assistance_settings")
    assert (saved["provider"], saved["model"], saved["fallback_model"]) == (
        "yandex_ai_studio", "yandex_flash", "yandex_glm"
    )
    assert (saved["failure_threshold"], saved["failure_window_seconds"], saved["pause_seconds"]) == (
        3, 75, 105
    )


def test_confirmation_is_personal_and_conflicts_preserve_the_draft(client: TestClient) -> None:
    sign_in_as(client, "admin")
    _, original = _preview(client, _form(client))
    _, stale = _preview(client, _form(client, target_length="520"))
    original_cookies = dict(client.cookies)
    client.cookies.clear()
    sign_in_as(client, "admin", "second@example.com")
    second = _form(client, target_length="320")
    wrong_admin = client.post(PATH, data={**original, "csrf_token": second["csrf_token"]})
    assert wrong_admin.status_code == 400 and _version() == 1
    _, fresh = _preview(client, second)
    client.post(PATH, data=fresh)
    stale_form = client.post(PATH, data={**second, "target_length": "520"})
    assert stale_form.status_code == 409
    assert "Настройки уже изменились" in stale_form.text
    assert find_input(parse_page(stale_form.text), "target_length")["value"] == "520"
    client.cookies.clear()
    client.cookies.update(original_cookies)
    stale_confirmation = client.post(PATH, data=stale)
    assert stale_confirmation.status_code == 409
    assert "Открыть свежую редакцию" in stale_confirmation.text
    assert find_input(parse_page(stale_confirmation.text), "target_length")["value"] == "520"
    assert query("SELECT target_length FROM product_assistance_settings")[0]["target_length"] == 320


def test_live_tariff_changes_keep_seller_usage_and_midnight_boundary(
    client: TestClient, monkeypatch: pytest.MonkeyPatch,
) -> None:
    sign_in_as(client, "seller")
    seller = signed_in_user_id()
    client.cookies.clear()
    sign_in_as(client, "admin", "settings@example.com")
    now = datetime(2026, 12, 16, 20, 59, tzinfo=UTC)
    free = SellerTariff(Tariff.FREE, TARIFF_LIMITS[Tariff.FREE])
    pro = SellerTariff(Tariff.PRO, TARIFF_LIMITS[Tariff.PRO])

    async def insert_usage() -> None:
        async with worker_session() as session:
            usage = await find_project_usage(session, now)
            assert usage.resets_at == now + timedelta(minutes=1)
            session.add(ProjectDailyUsage(
                period_start=usage.period_start, fills_used=20, fills_reserved=1,
                descriptions_used=30, descriptions_reserved=2,
                transcriptions_used=9, transcriptions_reserved=1,
            ))
            session.add(SellerDailyUsage(seller_id=seller, period_start=usage.period_start, used=2, reserved=1))
            await session.commit()

    async def read(tariff: SellerTariff, instant: datetime = now):
        async with worker_session() as session:
            # Проверяем полные условия админки, включая ещё не запущенные режимы.
            project = await find_project_usage(session, instant)
            counter = await find_seller_usage(session, seller, project.period_start)
            return assistance_form(tariff, await find_settings(session), project, counter)

    asyncio.run(insert_usage())
    assert asyncio.run(read(free)) is None
    ready = replace(available_models(), ready=frozenset({DescriptionModelKey.PRIMARY}))
    monkeypatch.setitem(app.dependency_overrides, available_models, lambda: ready)
    form = _form(client, enabled="1")
    assert "Распознавание речи пока не подключено" in client.post(PATH, data=form).text
    ready = replace(ready, transcription_available=True)
    _, save = _preview(client, form)
    # Доступность исполнителя могла поменяться после предпросмотра.
    ready = replace(ready, transcription_available=False)
    assert client.post(PATH, data=save).status_code == 400
    assert _version() == 1
    ready = replace(ready, transcription_available=True)
    assert client.post(PATH, data=save, follow_redirects=False).status_code == 303
    basic = asyncio.run(read(free))
    assert basic.access.remaining_fills == 1 and not basic.access.voice_allowed
    assert basic.benefits.voice and basic.benefits.max_photos == 5
    upgraded = asyncio.run(read(pro))
    assert upgraded.access.remaining_fills == 7 and upgraded.access.remaining_voice_fills == 0
    assert upgraded.access.max_photos_with_voice == 2 and upgraded.benefits is None

    # Перенос в базовый и выравнивание условий без перезапуска и сброса расхода.
    form.update(version="2", free_voice_allowed="1", free_max_photos="5",
                free_max_photos_with_voice="2", transcriptions="12")
    html, save = _preview(client, form)
    assert "assistance__benefits" not in html
    assert client.post(PATH, data=save, follow_redirects=False).status_code == 303
    changed = asyncio.run(read(free))
    assert changed.benefits is None and changed.access.settings_version == 3
    assert changed.access.voice_allowed and changed.access.remaining_voice_fills == 1
    tomorrow = asyncio.run(read(free, now + timedelta(minutes=1)))
    assert tomorrow.access.remaining_voice_fills == 4
    form.pop("free_voice_allowed")
    form.update(version="3", free_daily_fill_limit="1")
    _, save = _preview(client, form)
    client.post(PATH, data=save)
    changed = asyncio.run(read(free))
    assert changed.access.remaining_fills == 0 and not changed.access.voice_allowed


def test_settings_snapshot_releases_the_connection_before_form_upload() -> None:
    async def read() -> None:
        async with worker_session() as session:
            await session.connection()
            page = await load_settings(session, available_models(), datetime.now(UTC))
            assert not session.in_transaction()
            assert page.settings.version == 1

    asyncio.run(read())


def test_concurrent_saves_keep_the_winning_revision_together() -> None:
    async def race() -> None:
        async with worker_session() as session:
            original = await find_settings(session)

        async def submit(limit: int) -> bool:
            proposed = replace(
                original,
                limits=replace(original.limits, fills=limit),
                policies=tuple(replace(p, daily_fill_limit=limit) for p in original.policies),
            )
            async with worker_session() as session:
                try:
                    await save_settings(session, proposed, available_models())
                except SettingsChanged:
                    return False
                return True

        first, second = await asyncio.gather(submit(5), submit(10))
        assert first != second
        async with worker_session() as session:
            current = await find_settings(session)
        assert current.version == 2 and current.limits.fills == (5 if first else 10)
        assert all(p.daily_fill_limit == current.limits.fills for p in current.policies)

    asyncio.run(race())
