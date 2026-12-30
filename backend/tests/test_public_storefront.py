import asyncio
import re
import uuid
from collections.abc import Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
from conftest import (
    add_product,
    approved_content,
    category_id,
    csrf_token_from,
    find_input,
    insert_photo,
    log_in,
    log_out,
    new_photo_id,
    parse_page,
    product_id_from,
    query,
    seller_with_approved_trade_point,
    set_trade_point_status,
    sign_in_as,
    signed_in_user_id,
    trade_point_slug,
)
from fastapi.testclient import TestClient
from sqlalchemy import event

from app import worker
from app.core.database import engine, worker_session
from app.core.file_storage import get_file_storage
from app.core.local_time import DISPLAY_TIMEZONE
from app.core.rate_limit import InMemoryRateLimiter
from app.modules.catalog.domain.errors import (
    CustomerPhoneUnavailable,
    ModerationItemChanged,
)
from app.modules.catalog.domain.phone_reveal_action import PhoneRevealAction
from app.modules.catalog.domain.phone_reveal_count import (
    PhoneRevealSource,
    reveal_month,
)
from app.modules.catalog.domain.product import Product
from app.modules.catalog.domain.storefront_banner import BannerInput
from app.modules.catalog.domain.trade_point import TradePoint
from app.modules.catalog.features.delete_expired_phone_actions.service import (
    delete_expired_phone_actions,
)
from app.modules.management_app.features.moderation.service import approve_banner
from app.modules.photos.features.delete_unused_photos.service import (
    delete_unused_photos,
)
from app.modules.seller_app.domain.phone_reveal_summary import (
    PhoneRevealMetric,
    PhoneRevealSummaryStrategy,
)
from app.modules.seller_app.features.edit_storefront_banner.service import save_banner
from app.modules.seller_app.features.my_trade_point import storefront as panel
from app.modules.site.features.reveal_phone import pages as phone_pages
from app.modules.site.features.reveal_phone.service import reveal_phone
from app.modules.site.features.view_storefront import layout
from app.modules.site.features.view_storefront.ordering import (
    STOREFRONT_ORDERINGS,
    StorefrontOrder,
    StorefrontOrderingStrategy,
)
from app.modules.site.features.view_storefront.service import MAX_SHOWN, PORTION_SIZE


def _add(client: TestClient, point: str, **fields: str) -> str:
    product = product_id_from(add_product(client, point, **fields))
    query("UPDATE products SET moderation_status = 'approved' WHERE id = :id", id=uuid.UUID(product))
    return product


def _post(client: TestClient, path: str, **fields: str):
    return client.post(
        path, data={"csrf_token": csrf_token_from(client, "/account"), **fields}, follow_redirects=False
    )


@pytest.mark.parametrize("method, path", [("GET", "/api/products/unknown"), ("POST", "/api/phone")])
def test_storefront_does_not_handle_api_paths(client: TestClient, method: str, path: str) -> None:
    response = client.request(method, path)
    assert response.status_code == 404
    assert response.headers["content-type"].startswith("application/json")
    error = response.json()["error"]
    assert error["code"] == "NOT_FOUND" and error["request_id"]


def test_public_access_and_owner_preview(client: TestClient) -> None:
    point = seller_with_approved_trade_point(client)
    path = "/account/points/" + point
    shop = "/" + trade_point_slug(point)
    assert "Товары пока не добавлены" in client.get(shop).text
    assert "Предпросмотр" in client.get(path).text
    assert "store-cover" in client.get(shop).text
    assert _post(client, path + "/cover", enabled="0").status_code == 303
    assert "store-cover" not in client.get(shop).text
    assert client.post(path + "/cover", data={"enabled": "1"}).status_code == 403
    pdf = client.get(path + "/qr.pdf")
    assert pdf.status_code == 200 and pdf.content.startswith(b"%PDF-")
    assert "no-store" in pdf.headers["cache-control"]
    set_trade_point_status(point, "pending")
    assert client.get(shop + "?preview=1").status_code == 404
    assert client.get(path + "/qr.pdf").status_code == 404
    preview = client.get(path + "/preview")
    assert "Только для вас" in preview.text and "noindex" in preview.text
    assert "no-store" in preview.headers["cache-control"]
    assert "data-share-url" not in preview.text and "data-reveal-phone" not in preview.text
    log_out(client)
    sign_in_as(client, "seller", "other@example.com")
    assert client.get(path + "/preview").status_code == 404
    assert _post(client, path + "/cover", enabled="1").status_code == 404


def test_product_visibility_filters_and_return(client: TestClient) -> None:
    point = seller_with_approved_trade_point(client)
    shop = "/" + trade_point_slug(point)
    first = _add(client, point, name="Ёлка зелёная", price="500")
    second = _add(client, point, name="Ёлка белая", price="900")
    sold = _add(client, point, name="Ёлка синяя", price="100", availability="out_of_stock")
    add_product(client, point, name="Скрытая позиция")
    log_out(client)
    page = client.get(shop + "?order=price_asc&q=елка")
    assert page.status_code == 200
    assert page.text.index(first) < page.text.index(second) < page.text.index(sold)
    assert "Скрытая позиция" not in client.get(shop).text
    assert sold not in client.get(shop + "?stock=1").text
    assert first not in client.get(shop + "?q=%25").text
    assert "Нет в наличии" in client.get(f"{shop}/products/{sold}").text
    detail = client.get(f"{shop}/products/{first}?order=price_asc&stock=1&next=https://example.com")
    assert f"{shop}?stock=1&amp;order=price_asc#product-{first}" in detail.text
    assert "example.com" not in detail.text
    assert client.get(f"{shop}/products/not-an-id").status_code == 404
    query("UPDATE products SET is_hidden = true WHERE id=:id", id=uuid.UUID(first))
    assert client.get(f"{shop}/products/{first}").status_code == 404
    assert first not in client.get(shop).text
    query("UPDATE users SET status='blocked'")
    assert client.get(shop).status_code == 404
    assert client.get(f"{shop}/products/{sold}").status_code == 404


def _button(client: TestClient, path: str) -> dict[str, str]:
    page = parse_page(client.get(path).text)
    return {key: find_input(page, key)["value"] for key in ("csrf_token", "action")}


def test_phone_review_count_and_replacement(client: TestClient) -> None:
    point = seller_with_approved_trade_point(client)
    product = _add(client, point)
    shop = "/" + trade_point_slug(point)
    path = f"/account/points/{point}/phone"
    # Вымышленный номер в зарезервированной для примеров серии 555-01xx.
    number = "+12025550123"
    assert client.get(path).status_code == 200
    assert _post(client, path, phone=number).status_code == 303
    assert "Показать телефон" not in client.get(shop).text
    log_out(client)
    sign_in_as(client, "admin", "review@example.com")
    queue = client.get("/account/customer-phones")
    assert number in queue.text
    forms = re.findall(r"<form\b[^>]*>.*?</form>", queue.text, re.DOTALL)
    rejection = next(form for form in forms if 'name="reason"' in form)
    assert 'value="rejected"' in rejection and 'value="approved"' not in rejection
    assert 'name="reason" required' in rejection
    revision = find_input(parse_page(queue.text), "revision")["value"]
    review_path = f"/account/customer-phones/{point}/review"
    decision = {"revision": revision, "verdict": "approved"}
    assert client.post(review_path, data=decision).status_code == 403
    assert query("SELECT status FROM trade_point_phones")[0]["status"] == "pending"
    assert _post(client, review_path, revision=revision, verdict="approved").status_code == 303
    log_out(client)
    assert number not in client.get(shop).text
    form = _button(client, shop)
    assert client.post(shop + "/phone", data={"action": form["action"]}).status_code == 403
    for _ in range(2):
        response = client.post(shop + "/phone", data=form)
        assert f"tel:{number}" in response.text and "no-store" in response.headers["cache-control"]
    card = _button(client, f"{shop}/products/{product}")
    assert number in client.post(shop + "/phone", data=card).text
    assert query("SELECT sum(count) AS total FROM phone_reveal_counts")[0]["total"] == 2
    log_in(client)
    assert number in client.post(shop + "/phone", data=_button(client, shop)).text
    assert query("SELECT sum(count) AS total FROM phone_reveal_counts")[0]["total"] == 2
    assert _post(client, path, phone="+12025550124").status_code == 303
    stale = {**form, "csrf_token": csrf_token_from(client, "/account")}
    assert client.post(shop + "/phone", data=stale).status_code == 404
    log_out(client)
    log_in(client, email="review@example.com")
    assert _post(client, review_path, revision=revision, verdict="approved").status_code == 409
    current = find_input(parse_page(client.get("/account/customer-phones").text), "revision")["value"]
    assert _post(client, review_path, revision=current, verdict="approved").status_code == 303
    log_out(client)
    fresh = _button(client, shop)
    stale = {**form, "csrf_token": fresh["csrf_token"]}
    denied = client.post(shop + "/phone", data=stale)
    assert denied.status_code == 404 and "+12025550124" not in denied.text
    assert "+12025550124" in client.post(shop + "/phone", data=fresh).text
    assert query("SELECT sum(count) AS total FROM phone_reveal_counts")[0]["total"] == 3


def test_storefront_controls_require_owner_or_moderator_and_csrf(client: TestClient) -> None:
    point = seller_with_approved_trade_point(client)
    path = f"/account/points/{point}"
    queue = "/account/customer-phones"
    review = f"{queue}/{point}/review"
    number = "+12025550123"
    for action in ("/phone", "/banner", "/banner/visibility", "/cover"):
        assert client.post(path + action, data={"phone": number, "enabled": "0"}).status_code == 403
    assert not query("SELECT * FROM trade_point_phones")
    assert _post(client, path + "/phone", phone=number).status_code == 303
    revision = str(query("SELECT revision FROM trade_point_phones")[0]["revision"])
    for url in (queue, "/account/moderation/banners"):
        response = client.get(url, follow_redirects=False)
        assert response.status_code == 303 and response.headers["location"] == "/account"
    denied = _post(client, review, revision=revision, verdict="approved")
    assert denied.status_code == 303 and denied.headers["location"] == "/account"
    assert query("SELECT status FROM trade_point_phones")[0]["status"] == "pending"
    log_out(client)
    for url in (path + "/preview", path + "/qr.pdf", path + "/phone", path + "/banner", queue):
        response = client.get(url, follow_redirects=False)
        assert response.status_code == 303 and response.headers["location"] == "/login"
        assert number not in response.text


def test_phone_form_stops_working_when_point_becomes_unavailable(client: TestClient) -> None:
    point = seller_with_approved_trade_point(client)
    shop = "/" + trade_point_slug(point)
    product = _add(client, point)
    number = "+12025550123"
    assert _post(client, f"/account/points/{point}/phone", phone=number).status_code == 303
    query("UPDATE trade_point_phones SET status='approved'")
    log_out(client)
    forms = [_button(client, url) for url in (shop, f"{shop}/products/{product}")]
    foreign = client.post(shop + "/phone", data=forms[0], headers={"Origin": "https://other.invalid"})
    assert foreign.status_code == 403 and number not in foreign.text
    set_trade_point_status(point, "pending")
    for form in forms:
        response = client.post(shop + "/phone", data=form)
        assert response.status_code == 404 and number not in response.text
        assert "no-store" in response.headers["cache-control"]
    set_trade_point_status(point, "approved")
    query("UPDATE users SET status='blocked'")
    for form in forms:
        assert client.post(shop + "/phone", data=form).status_code == 404
    assert not query("SELECT * FROM phone_reveal_counts")
    assert not query("SELECT * FROM used_phone_reveal_actions")


def test_banner_is_moderated_separately_and_loses_deleted_target(client: TestClient) -> None:
    point = seller_with_approved_trade_point(client)
    product = _add(client, point)
    path = f"/account/points/{point}/banner"
    shop = "/" + trade_point_slug(point)
    assert client.get(path).status_code == 200
    today = datetime.now(DISPLAY_TIMEZONE).date().isoformat()
    values = {
        "title": "Фестиваль скидок",
        "photo_ids": new_photo_id(),
        "first_day": today,
        "last_day": today,
        "target": "product:" + product,
    }
    key = f"photos/{values['photo_ids']}/small.webp"
    get_file_storage().save(key, b"banner", "image/webp")
    public = f"/media/public/{key}"
    private = f"/account/media/{key}"
    assert _post(client, path, **values).status_code == 303
    assert client.get(public).status_code == 404
    assert values["title"] not in client.get(shop).text
    assert "Больше фото — в тарифе Pro" not in client.get(path).text
    log_out(client)
    sign_in_as(client, "admin", "review@example.com")
    queue = client.get("/account/moderation/banners")
    assert values["title"] in queue.text
    assert client.get(private).content == b"banner"
    version = find_input(parse_page(queue.text), "requested_at")["value"]
    banner = query("SELECT id FROM storefront_banners")[0]["id"]
    approve = f"/account/moderation/banners/{banner}/approve"
    assert _post(client, approve, requested_at=version).status_code == 303
    assert _post(client, approve, requested_at=version).status_code == 303
    content = approved_content("storefront_banner", banner, version)
    assert content["photos"] == [values["photo_ids"]]
    assert client.get(private).status_code == 404
    assert client.get(public).content == b"banner"
    query("UPDATE storefront_banners SET starts_at=starts_at-interval '2 days', ends_at=ends_at-interval '2 days'")
    assert client.get(public).status_code == 404
    query("UPDATE storefront_banners SET starts_at=starts_at+interval '2 days', ends_at=ends_at+interval '2 days'")
    assert values["title"] in client.get(shop).text
    query("UPDATE products SET availability='out_of_stock'")
    assert client.get(public).status_code == 404
    assert values["title"] not in client.get(shop).text
    query("UPDATE products SET availability='in_stock'")
    assert values["title"] in client.get(shop).text
    log_out(client)
    log_in(client)
    assert _post(client, path + "/visibility", enabled="0").status_code == 303
    assert client.get(public).status_code == 404
    assert values["title"] not in client.get(shop).text
    assert _post(client, path + "/visibility", enabled="1").status_code == 303
    assert client.get(public).content == b"banner"
    assert values["title"] in client.get(shop).text
    assert _post(client, path, **{**values, "title": "Другая афиша"}).status_code == 303
    assert client.get(public).status_code == 404
    assert "store-promo" not in client.get(shop).text
    assert client.get(f"{shop}/products/{product}").status_code == 200
    query("DELETE FROM products")
    assert query("SELECT product_id FROM storefront_banners")[0]["product_id"] is None
    assert "Выберите новую цель" in client.get(path).text
    log_out(client)
    log_in(client, email="review@example.com")
    assert _post(client, approve, requested_at=version).status_code == 409


def test_independent_layout_order_and_summary(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    point = seller_with_approved_trade_point(client)
    shop = "/" + trade_point_slug(point)
    first = _add(client, point, name="AAA модель")
    second = _add(client, point, name="BBB модель")
    sold = _add(client, point, name="000 модель", availability="out_of_stock")
    query(
        "INSERT INTO phone_reveal_counts (trade_point_id,month,source,count) "
        "VALUES (:id,:month,'storefront',7), (:id,:month,'product',5)",
        id=uuid.UUID(point),
        month=reveal_month(datetime.now(UTC)),
    )
    path = "/account/points/" + point
    assert "12 раз" in client.get(path).text
    page = client.get(shop).text
    assert page.index(second) < page.index(first) < page.index(sold)
    assert page.index("store-identity") < page.index("store-grid")

    class CatalogFirst(layout.StorefrontLayout):
        def compose(self, data):
            base = layout.BalanceLayout().compose(data)
            return replace(base, blocks=tuple(reversed(base.blocks)))

    class ByName(StorefrontOrderingStrategy):
        def order_terms(self):
            return (Product.name,)

    class BySource(PhoneRevealSummaryStrategy):
        def summarize(self, counts_by_source: Mapping[PhoneRevealSource, int]):
            return tuple(
                PhoneRevealMetric(key.value, counts_by_source.get(key, 0)) for key in PhoneRevealSource
            )

    monkeypatch.setattr(layout, "STOREFRONT_LAYOUT", CatalogFirst())
    for url in (shop, path + "/preview"):
        page = client.get(url).text
        assert page.index("store-grid") < page.index("store-identity")
    monkeypatch.setitem(STOREFRONT_ORDERINGS, StorefrontOrder.NEWEST, ByName())
    for url in (shop, path + "/preview"):
        page = client.get(url).text
        assert page.index(first) < page.index(second) < page.index(sold)
    assert sold not in client.get(shop + "?stock=1").text
    monkeypatch.setattr(panel, "PHONE_REVEAL_SUMMARY", BySource())
    page = client.get(path).text
    assert "7 раз" in page and "5 раз" in page and "12 раз" not in page


def test_parallel_phone_reveals_claim_each_action_once(client: TestClient) -> None:
    point = seller_with_approved_trade_point(client)
    product = uuid.UUID(_add(client, point))
    slug = trade_point_slug(point)
    point_id = uuid.UUID(point)
    version = uuid.uuid4()
    now = datetime.now(UTC)
    query(
        "INSERT INTO trade_point_phones (trade_point_id, phone, revision, status, requested_at) "
        "VALUES (:id, '+12025550123', :version, 'approved', now())",
        id=point_id,
        version=version,
    )
    action = PhoneRevealAction(uuid.uuid4(), point_id, version, None, now + timedelta(minutes=30))

    async def open_phone(key: PhoneRevealAction) -> None:
        async with worker_session() as session:
            await reveal_phone(session, slug, key, None, now)

    async def run() -> None:
        await asyncio.wait_for(
            asyncio.gather(
                open_phone(action),
                open_phone(action),
                open_phone(replace(action, id=uuid.uuid4())),
                open_phone(replace(action, id=uuid.uuid4(), product_id=product)),
            ),
            timeout=12,
        )
        async with worker_session() as session:
            assert await delete_expired_phone_actions(session, now) == 0
            assert await delete_expired_phone_actions(session, action.expires_at) == 3
            assert await delete_expired_phone_actions(session, action.expires_at) == 0
            with pytest.raises(CustomerPhoneUnavailable):
                await reveal_phone(session, slug, action, None, action.expires_at)

    asyncio.run(run())
    assert {row["source"]: row["count"] for row in query("SELECT * FROM phone_reveal_counts")} == {
        "storefront": 2,
        "product": 1,
    }


def test_concurrent_banner_saves_and_category_target(client: TestClient) -> None:
    point = seller_with_approved_trade_point(client)
    seller_id = signed_in_user_id()
    shop = "/" + trade_point_slug(point)
    _add(client, point)
    today = datetime.now(DISPLAY_TIMEZONE).date().isoformat()
    raw = BannerInput("Афиша по категории", new_photo_id(), today, today, category_id=category_id())
    now = datetime.now(UTC)

    async def submit() -> bool:
        async with worker_session() as session:
            return await save_banner(session, seller_id, uuid.UUID(point), raw, now)

    async def run() -> None:
        results = await asyncio.wait_for(asyncio.gather(submit(), submit()), timeout=12)
        assert sorted(results) == [False, True]

    asyncio.run(run())
    assert len(query("UPDATE storefront_banners SET moderation_status='approved' RETURNING id")) == 1
    assert f"?category={raw.category_id}#catalog" in client.get(shop).text
    foreign = insert_photo(None)
    response = _post(
        client,
        f"/account/points/{point}/banner",
        title=raw.title,
        photo_ids=foreign,
        first_day=today,
        last_day=today,
        target="category:" + raw.category_id,
    )
    assert response.status_code == 400
    assert raw.title in client.get(shop).text
    query("UPDATE products SET is_hidden=true")
    assert raw.title not in client.get(shop).text


def test_missing_city_and_closed_city_take_different_paths(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.modules.site.features.city_landing import pages

    async def forbidden(*args):
        pytest.fail("Закрытый город не должен попадать в поиск точки")

    monkeypatch.setattr(pages, "storefront_page", forbidden)
    assert client.get("/gorlovka").status_code == 404


def test_cannot_use_another_store_product_or_stale_phone_action(client: TestClient) -> None:
    first = seller_with_approved_trade_point(client)
    product = _add(client, first)
    first_shop = "/" + trade_point_slug(first)
    _post(client, f"/account/points/{first}/phone", phone="+12025550123")
    query("UPDATE trade_point_phones SET status='approved'")
    log_out(client)
    second = seller_with_approved_trade_point(client, "other@example.com")
    other_shop = "/" + trade_point_slug(second)
    assert client.get(f"{other_shop}/products/{product}").status_code == 404
    form = _button(client, f"{first_shop}/products/{product}")
    assert client.post(other_shop + "/phone", data=form).status_code == 404
    query("UPDATE products SET moderation_status='pending'")
    assert client.post(first_shop + "/phone", data=form).status_code == 404
    assert not query("SELECT * FROM phone_reveal_counts")
    assert _post(client, f"/account/points/{first}/phone", phone="+12025550126").status_code == 404
    assert client.get(f"/account/points/{first}/qr.pdf").status_code == 404


def test_catalog_portions_are_bounded_and_do_not_query_each_product(client: TestClient) -> None:
    point = seller_with_approved_trade_point(client)
    shop = "/" + trade_point_slug(point)
    _add(client, point)
    log_out(client)

    def load(query_string: str) -> tuple[str, int]:
        count = 0

        def count_query(*args) -> None:
            nonlocal count
            count += 1

        event.listen(engine.sync_engine, "before_cursor_execute", count_query)
        try:
            page = client.get(shop + query_string)
            assert page.status_code == 200
            return page.text, count
        finally:
            event.remove(engine.sync_engine, "before_cursor_execute", count_query)

    one, baseline = load("?order=price_desc")
    assert baseline > 0 and one.count('class="store-tile"') == 1
    # Цены равны. Детерминированный порядок по id нужен и на границе двух порций.
    query(
        """
        WITH copies AS (
            INSERT INTO products (id, trade_point_id, category_id, name, search_key, condition,
                has_marking_code, price, price_unit, availability, is_hidden, moderation_status,
                moderation_requested_at)
            SELECT gen_random_uuid(), trade_point_id, category_id, name, search_key, condition,
                has_marking_code, price, price_unit, availability, is_hidden, moderation_status,
                moderation_requested_at
            FROM products CROSS JOIN generate_series(1, :size)
            RETURNING id
        )
        INSERT INTO product_photos (product_id, photo_id, position)
        SELECT copies.id, product_photos.photo_id, 0
        FROM copies CROSS JOIN product_photos WHERE product_photos.position = 0
        """,
        size=MAX_SHOWN,
    )
    ordered = [str(row["id"]) for row in query("SELECT id FROM products ORDER BY id DESC")]
    initial, count = load("?order=price_desc")
    assert count == baseline
    assert re.findall('id="product-([^"]+)"', initial) == ordered[:PORTION_SIZE]
    assert (
        f"order=price_desc&amp;shown={2 * PORTION_SIZE}#product-{ordered[PORTION_SIZE - 1]}" in initial
    )
    full, count = load("?order=price_desc&shown=9999999")
    assert count == baseline
    assert re.findall('id="product-([^"]+)"', full) == ordered[:MAX_SHOWN]
    assert f"order=price_desc&amp;offset={MAX_SHOWN}#catalog" in full
    last, _ = load(f"?order=price_desc&offset={MAX_SHOWN}")
    assert re.findall('id="product-([^"]+)"', last) == ordered[MAX_SHOWN:]
    assert f"order=price_desc&amp;shown={MAX_SHOWN}#catalog" in last


def test_phone_limit_is_shared_between_product_and_storefront(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    point = seller_with_approved_trade_point(client)
    product = _add(client, point)
    shop = "/" + trade_point_slug(point)
    _post(client, f"/account/points/{point}/phone", phone="+12025550123")
    query("UPDATE trade_point_phones SET status='approved'")
    log_out(client)
    monkeypatch.setattr(
        phone_pages, "PHONE_REVEALS_PER_IP", InMemoryRateLimiter(max_attempts=1, window_seconds=60)
    )
    assert client.post(shop + "/phone", data=_button(client, shop)).status_code == 200
    limited = client.post(shop + "/phone", data=_button(client, f"{shop}/products/{product}"))
    assert limited.status_code == 429 and 0 < int(limited.headers["Retry-After"]) <= 60
    assert "+12025550123" not in limited.text
    assert query("SELECT sum(count) AS total FROM phone_reveal_counts")[0]["total"] == 1


def test_banner_review_cannot_publish_concurrent_edit(client: TestClient) -> None:
    point = seller_with_approved_trade_point(client)
    seller_id = signed_in_user_id()
    product = _add(client, point)
    shop = "/" + trade_point_slug(point)
    path = f"/account/points/{point}/banner"
    today = datetime.now(DISPLAY_TIMEZONE).date().isoformat()
    raw = BannerInput("Первый заголовок", new_photo_id(), today, today, product_id=product)
    values = {
        "title": raw.title,
        "photo_ids": raw.photo_id,
        "first_day": today,
        "last_day": today,
        "target": "product:" + product,
    }
    assert _post(client, path, **values).status_code == 303
    log_out(client)
    sign_in_as(client, "admin", "review@example.com")
    admin_id = signed_in_user_id()
    row = query("SELECT id, moderation_requested_at FROM storefront_banners")[0]
    version = row["moderation_requested_at"]
    endpoint = f"/account/moderation/banners/{row['id']}"
    updated = replace(raw, title="Замена заголовка")

    async def decide() -> None:
        async with worker_session() as session:
            try:
                await approve_banner(session, admin_id, row["id"], version.isoformat())
            except ModerationItemChanged:
                # Правка успела первой. Решение о старом тексте уже недействительно.
                pass

    async def edit() -> None:
        async with worker_session() as session:
            assert await save_banner(session, seller_id, uuid.UUID(point), updated, version)

    async def race() -> None:
        await asyncio.wait_for(asyncio.gather(decide(), edit()), timeout=12)

    asyncio.run(race())
    current = query("SELECT * FROM storefront_banners")[0]
    assert current["title"] == updated.title and current["moderation_status"] == "pending"
    assert current["moderation_requested_at"] > version
    assert _post(client, endpoint + "/approve", requested_at=version.isoformat()).status_code == 409
    assert updated.title not in client.get(shop).text
    rejected = _post(
        client,
        endpoint + "/reject",
        requested_at=current["moderation_requested_at"].isoformat(),
        reason="unclear_text",
        comment="Уточните условие предложения",
    )
    assert rejected.status_code == 303
    log_out(client)
    log_in(client)
    assert "Уточните условие предложения" in client.get(path).text
    assert _post(client, path, **{**values, "title": "Уточнённые условия"}).status_code == 303
    log_out(client)
    log_in(client, email="review@example.com")
    queue = client.get("/account/moderation/banners")
    checked = find_input(parse_page(queue.text), "requested_at")["value"]
    assert _post(client, endpoint + "/approve", requested_at=checked).status_code == 303
    assert "Уточнённые условия" in client.get(shop).text


def test_banner_photo_survives_cleanup_even_with_previous_worker(client: TestClient) -> None:
    point = seller_with_approved_trade_point(client)
    product = _add(client, point)
    today = datetime.now(DISPLAY_TIMEZONE).date().isoformat()
    photo = new_photo_id()
    assert (
        _post(
            client,
            f"/account/points/{point}/banner",
            title="Товар недели",
            photo_ids=photo,
            first_day=today,
            last_day=today,
            target="product:" + product,
        ).status_code
        == 303
    )
    photo_id = uuid.UUID(photo)
    query("UPDATE photos SET unused_since=now() - interval '30 days' WHERE id=:id", id=photo_id)
    # Старый воркер после отката не знает об афишах. FK останавливает его до удаления файла.
    previous = tuple(
        usage for usage in worker.PHOTO_USAGES if usage.class_.__tablename__ != "storefront_banners"
    )
    now = datetime.now(UTC)
    assert asyncio.run(delete_unused_photos(previous, now)) == 0
    assert (
        query("SELECT unused_since FROM photos WHERE id=:id", id=photo_id)[0]["unused_since"] is not None
    )
    assert asyncio.run(delete_unused_photos(worker.PHOTO_USAGES, now)) == 0
    assert query("SELECT unused_since FROM photos WHERE id=:id", id=photo_id)[0]["unused_since"] is None


def test_rejected_phone_can_be_resubmitted_and_removed(client: TestClient) -> None:
    point = seller_with_approved_trade_point(client)
    path = f"/account/points/{point}/phone"
    review = f"/account/customer-phones/{point}/review"
    shop = "/" + trade_point_slug(point)
    assert _post(client, path, phone="нет номера").status_code == 400
    assert _post(client, path, phone="+1 (202) 555-0123").status_code == 303
    log_out(client)
    sign_in_as(client, "admin", "review@example.com")
    old = str(query("SELECT revision FROM trade_point_phones")[0]["revision"])
    assert _post(client, review, revision=old, verdict="rejected").status_code == 400
    assert (
        _post(
            client, review, revision=old, verdict="rejected", reason="Сверьте номер ещё раз"
        ).status_code
        == 303
    )
    log_out(client)
    log_in(client)
    assert "Сверьте номер ещё раз" in client.get(path).text
    assert "Показать телефон" not in client.get(shop).text
    assert _post(client, path, phone="+12025550123").status_code == 303
    new = str(query("SELECT revision FROM trade_point_phones")[0]["revision"])
    assert new != old
    log_out(client)
    log_in(client, email="review@example.com")
    assert _post(client, review, revision=old, verdict="approved").status_code == 409
    assert _post(client, review, revision=new, verdict="approved").status_code == 303
    log_out(client)
    log_in(client)
    assert _post(client, path, phone="+1 (202) 555-0123").status_code == 303
    form = _button(client, shop)
    assert _post(client, path).status_code == 400
    for blank in ("", "  "):
        assert _post(client, path, phone=blank).status_code == 400
    assert _post(client, path, remove_revision=old).status_code == 409
    assert "Показать телефон" in client.get(shop).text
    page = parse_page(client.get(path).text)
    revision = find_input(page, "remove_revision")["value"]
    assert revision == new
    assert _post(client, path, remove_revision=revision).status_code == 303
    assert client.post(shop + "/phone", data=form).status_code == 404
    assert not query("SELECT * FROM trade_point_phones")


def test_current_slug_drives_sign_and_canonical_links(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.modules.catalog.dependencies import storefront_url
    from app.modules.seller_app.features.download_storefront_sign import (
        pages as sign_pages,
    )

    point = seller_with_approved_trade_point(client)
    product = _add(client, point)
    previous = trade_point_slug(point)
    current = "novaya-vitrina"
    captured = []
    encode = sign_pages.qr_png

    def record(url: str) -> bytes:
        captured.append(url)
        return encode(url)

    monkeypatch.setattr(sign_pages, "qr_png", record)
    pdf = f"/account/points/{point}/qr.pdf"
    assert client.get(pdf).status_code == 200
    query("UPDATE trade_points SET slug=:slug", slug=current)
    assert client.get("/" + previous).status_code == 404
    assert client.get(pdf).status_code == 200
    assert captured == [storefront_url(previous), storefront_url(current)]
    for suffix in ("", f"/products/{product}"):
        canonical = storefront_url(current) + suffix
        text = client.get(f"/{current}{suffix}?q=abc&stock=1&preview=1").text
        assert f'rel="canonical" href="{canonical}"' in text
        assert f'data-share-url="{canonical}"' in text
        image = next(meta for meta in parse_page(text).metas if meta.get("property") == "og:image")
        assert image["content"].startswith(storefront_url(current).removesuffix(current) + "media/public/")
        assert "noindex" in text


@pytest.mark.parametrize("entity", [TradePoint, Product])
def test_gallery_cannot_mix_approved_content_with_pending_photos(client: TestClient, entity: type) -> None:
    point = seller_with_approved_trade_point(client)
    path = "/" + trade_point_slug(point)
    if entity is Product:
        path += "/products/" + _add(client, point)
        change = """
            WITH changed AS (
                UPDATE products SET moderation_status='pending' RETURNING id
            )
            UPDATE product_photos SET photo_id=:photo FROM changed
            WHERE product_id=changed.id AND position=0 RETURNING photo_id
        """
    else:
        change = """
            WITH changed AS (
                UPDATE trade_points SET moderation_status='pending' RETURNING id
            )
            UPDATE trade_point_photos SET photo_id=:photo FROM changed
            WHERE trade_point_id=changed.id AND position=0 RETURNING photo_id
        """
    replacement = new_photo_id()
    log_out(client)
    edited = False

    # Во второй сессии меняем фото сразу после SELECT, который разрешил публикацию.
    def after_read(connection, statement, *args) -> None:
        nonlocal edited
        columns = getattr(statement, "column_descriptions", ())
        if edited or not columns or columns[0]["expr"] is not entity:
            return
        edited = True
        with ThreadPoolExecutor(max_workers=1) as pool:
            result = pool.submit(query, change, photo=uuid.UUID(replacement)).result(timeout=8)
        assert len(result) == 1

    event.listen(engine.sync_engine, "after_execute", after_read)
    try:
        page = client.get(path)
    finally:
        event.remove(engine.sync_engine, "after_execute", after_read)
    assert edited and page.status_code in (200, 404)
    assert replacement not in page.text
    assert client.get(path).status_code == 404
