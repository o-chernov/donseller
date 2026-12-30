import re
import uuid
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
from conftest import (
    add_product,
    confirm_email,
    create_trade_point,
    csrf_token_from,
    insert_photo,
    log_out,
    new_photo_id,
    own_photo_id,
    parse_page,
    product_form,
    product_id_from,
    query,
    register,
    seller_with_approved_trade_point,
    set_trade_point_status,
    trade_point_form,
    trade_point_id_from,
    trade_point_slug,
)
from fastapi.testclient import TestClient

from app.core.errors import AppError
from app.modules.catalog.domain.errors import (
    AvatarUnavailable,
    PhotosRequired,
    PhotoUnavailable,
    TooManyPhotos,
)
from app.modules.catalog.domain.moderation import ModerationStatus, find_new_photo_ids
from app.modules.catalog.domain.photo_set import (
    PhotoLimits,
    arrange_photo_links,
    parse_avatar_photo_id,
    parse_photo_ids,
)
from app.modules.catalog.domain.product import (
    Product,
    ProductInput,
    apply_product_fields,
    parse_product_input,
)
from app.modules.catalog.domain.product_photo import ProductPhoto
from app.modules.photos.domain.photo import Photo
from app.modules.tariffs.domain.tariff import TARIFF_LIMITS, Tariff

# Фото у товара и точки: сколько нужно и можно, порядок, чьи фото принимаются,
# что отправляет запись на проверку снова, аватарка точки

NOW = datetime(2026, 12, 7, 12, 0, tzinfo=UTC)
LIMITS = PhotoLimits(min_count=1, max_count=5)


# Правила без базы


def _photo() -> Photo:
    return Photo(id=uuid.uuid4(), width=1600, height=1200)


def _parse(raw_ids: list[str], limits: PhotoLimits = LIMITS) -> tuple[tuple, list[AppError]]:
    errors: list[AppError] = []
    return parse_photo_ids(raw_ids, limits, errors), errors


def test_photo_ids_keep_order_without_repeats() -> None:
    first, second = uuid.uuid4(), uuid.uuid4()

    photo_ids, errors = _parse([str(second), str(first), str(second)])

    assert photo_ids == (second, first)
    assert errors == []


def test_photo_count_is_limited() -> None:
    _, nothing = _parse([])
    _, too_many = _parse([str(uuid.uuid4()) for _ in range(6)])
    _, optional = _parse([], replace(LIMITS, min_count=0))

    assert [(type(error), error.params) for error in nothing] == [(PhotosRequired, {"min_count": 1})]
    assert [(type(error), error.params) for error in too_many] == [(TooManyPhotos, {"max_count": 5})]
    assert optional == []


def test_broken_ids_are_reported_as_unavailable_photo() -> None:
    errors: list[AppError] = []

    _, photo_errors = _parse([str(uuid.uuid4()), "../../etc/passwd"])
    assert parse_avatar_photo_id("", errors) is None
    assert errors == []
    parse_avatar_photo_id("abc", errors)

    assert [type(error) for error in photo_errors] == [PhotoUnavailable]
    assert [type(error) for error in errors] == [AvatarUnavailable]


# Фото, которое уже стояло, остаётся той же строкой в базе: меняется только место
def test_arranging_keeps_existing_links() -> None:
    old, kept, new = _photo(), _photo(), _photo()
    links = arrange_photo_links([], [old, kept], ProductPhoto)

    arranged = arrange_photo_links(links, [new, kept], ProductPhoto)

    assert [link.photo_id for link in arranged] == [new.id, kept.id]
    assert [link.position for link in arranged] == [0, 1]
    assert arranged[1] is links[1]


def test_new_photos_are_those_not_seen_before() -> None:
    before = {"name": "Унитаз", "photos": ["a", "b"], "avatar": "c"}

    assert find_new_photo_ids(before, {"photos": ["b"], "avatar": None}) == set()
    assert find_new_photo_ids(before, {"photos": ["c", "a"], "avatar": "b"}) == set()
    assert find_new_photo_ids(before, {"photos": ["a", "d"], "avatar": "e"}) == {"d", "e"}
    # В решениях до появления фото этих ключей нет
    assert find_new_photo_ids({"name": "Унитаз"}, {"photos": ["a"]}) == {"a"}


# Товар с двумя фото и этим статусом проверки
def _product(status: ModerationStatus, photos: list[Photo]) -> Product:
    product = Product(id=uuid.uuid4(), trade_point_id=uuid.uuid4(), is_hidden=False)
    _save(product, photos, NOW)
    product.moderation_status = status
    product.updated_at = NOW
    return product


def _save(product: Product, photos: list[Photo], now: datetime) -> bool:
    fields = parse_product_input(
        ProductInput(
            photo_ids=tuple(str(photo.id) for photo in photos),
            name="Унитаз-компакт",
            category_id=str(uuid.UUID(int=1)),
            price="12500",
            description="Сиденье с микролифтом, выпуск в стену",
        ),
        LIMITS,
    )
    return apply_product_fields(product, fields, photos, now)


LATER = NOW + timedelta(hours=1)


def test_approved_product_is_checked_again_only_for_new_photo() -> None:
    first, second, new = _photo(), _photo(), _photo()

    for photos, sent in (
        # Ничего не изменилось, переставили, убрали — проверка не нужна
        ([first, second], False),
        ([second, first], False),
        ([second], False),
        ([first, second, new], True),
        ([new], True),
    ):
        product = _product(ModerationStatus.APPROVED, [first, second])
        assert _save(product, photos, LATER) is sent
        assert product.moderation_status == (
            ModerationStatus.PENDING if sent else ModerationStatus.APPROVED
        )


# Пока товар на проверке, любое изменение фото — новая версия: решение о том,
# чего уже нет, не применится. Перестановка — нет: проверять нечего
def test_pending_product_gets_new_version_when_photos_change() -> None:
    first, second = _photo(), _photo()

    for photos, requested_at in (
        ([first, second], NOW),
        ([second, first], NOW),
        ([first], LATER),
        ([first, second, _photo()], LATER),
    ):
        product = _product(ModerationStatus.PENDING, [first, second])
        _save(product, photos, LATER)
        assert product.moderation_requested_at == requested_at


def test_saving_rejected_product_resubmits_it() -> None:
    photos = [_photo()]
    product = _product(ModerationStatus.REJECTED, photos)

    assert _save(product, photos, LATER)
    assert product.moderation_status == ModerationStatus.PENDING


# Фото лежат в своей таблице: без явной отметки строка товара не изменилась бы
def test_photo_change_updates_product_date() -> None:
    first, second = _photo(), _photo()
    product = _product(ModerationStatus.APPROVED, [first, second])

    _save(product, [first, second], LATER)
    assert product.updated_at == NOW

    _save(product, [second, first], LATER)
    assert product.updated_at == LATER


# Формы


def _photo_order(table: str, column: str, item_id: str) -> list[str]:
    rows = query(
        f"SELECT photo_id FROM {table} WHERE {column} = :id ORDER BY position", id=uuid.UUID(item_id)
    )
    return [str(row["photo_id"]) for row in rows]


def _product_photos(product_id: str) -> list[str]:
    return _photo_order("product_photos", "product_id", product_id)


def _trade_point_photos(trade_point_id: str) -> list[str]:
    return _photo_order("trade_point_photos", "trade_point_id", trade_point_id)


def _moderation(table: str, item_id: str) -> tuple[str, datetime, datetime]:
    [row] = query(
        f"SELECT moderation_status, moderation_requested_at, updated_at FROM {table} WHERE id = :id",
        id=uuid.UUID(item_id),
    )
    return row["moderation_status"], row["moderation_requested_at"], row["updated_at"]


def _edit_product(client: TestClient, trade_point_id: str, product_id: str, **overrides: object):
    form = product_form(**overrides)
    form["csrf_token"] = csrf_token_from(client, "/account/settings")
    return client.post(
        f"/account/points/{trade_point_id}/products/{product_id}/edit",
        data=form,
        follow_redirects=False,
    )


def _edit_trade_point(client: TestClient, trade_point_id: str, **overrides: object):
    form = trade_point_form(slug=trade_point_slug(trade_point_id), **overrides)
    form["csrf_token"] = csrf_token_from(client, "/account/settings")
    return client.post(
        f"/account/points/{trade_point_id}/edit", data=form, follow_redirects=False
    )


# Что форма отправит полем photo_ids: образец новой плитки выключен
def _form_photo_ids(html: str) -> list[str | None]:
    return [
        field["value"]
        for field in parse_page(html).inputs
        if field.get("name") == "photo_ids" and "disabled" not in field
    ]


@pytest.fixture
def seller(client: TestClient) -> TestClient:
    register(client)
    confirm_email()
    return client


def test_product_is_saved_with_photos_in_order(client: TestClient) -> None:
    trade_point_id = seller_with_approved_trade_point(client)
    photo_ids = [new_photo_id() for _ in range(3)]

    response = add_product(client, trade_point_id, photo_ids=photo_ids)

    product_id = product_id_from(response)
    assert _product_photos(product_id) == photo_ids
    # Форма правки — с теми же фото в том же порядке
    edit_page = client.get(f"/account/points/{trade_point_id}/products/{product_id}/edit").text
    assert _form_photo_ids(edit_page) == photo_ids
    assert f"/account/media/photos/{photo_ids[0]}/medium.webp" in edit_page
    assert "<span data-photo-count>3</span> из 5" in edit_page
    # В списке — миниатюра главного и ссылки на все большие для просмотра
    page = client.get(f"/account/points/{trade_point_id}").text
    assert f'src="/account/media/photos/{photo_ids[0]}/small.webp"' in page
    assert f'src="/account/media/photos/{photo_ids[1]}/small.webp"' not in page
    for photo_id in photo_ids:
        assert f'href="/account/media/photos/{photo_id}/large.webp"' in page
    assert 'data-photo-width="600" data-photo-height="600"' in page
    assert '<span class="product-thumbnail__count" aria-hidden="true">3</span>' in page


@pytest.mark.parametrize(
    ("count", "text"),
    [(0, "Добавьте хотя бы одно фото"), (6, "Можно добавить не больше 5 фото")],
)
def test_product_needs_one_to_five_photos(client: TestClient, count: int, text: str) -> None:
    trade_point_id = seller_with_approved_trade_point(client)

    response = add_product(
        client, trade_point_id, photo_ids=[new_photo_id() for _ in range(count)]
    )

    assert response.status_code == 400
    assert f'id="photo_ids-error">{text}</p>' in response.text
    assert query("SELECT id FROM products") == []


# Тариф даст больше фото — изменится только таблица пределов
def test_bigger_tariff_limit_allows_more_photos(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(
        TARIFF_LIMITS, Tariff.FREE, replace(TARIFF_LIMITS[Tariff.FREE], max_product_photos=7)
    )
    trade_point_id = seller_with_approved_trade_point(client)

    response = add_product(client, trade_point_id, photo_ids=[new_photo_id() for _ in range(7)])

    assert response.status_code == 303
    assert "из 7</p>" in client.get(f"/account/points/{trade_point_id}/products/new").text


# Id фото можно подставить в форму вручную: принимаются только свои
def test_other_sellers_and_missing_photos_are_refused(client: TestClient) -> None:
    register(client, email="olga@example.com")
    other_photo = new_photo_id()
    log_out(client)
    trade_point_id = seller_with_approved_trade_point(client)

    for photo_id in (other_photo, str(uuid.uuid4()), insert_photo(uploaded_by=None), "abc"):
        response = add_product(client, trade_point_id, photo_ids=[own_photo_id(), photo_id])
        assert response.status_code == 400
        assert "Часть фото больше недоступна" in response.text
    avatar = _edit_trade_point(client, trade_point_id, avatar_photo_id=other_photo)
    assert avatar.status_code == 400
    assert "Аватарка больше недоступна" in avatar.text
    assert query("SELECT id FROM products") == []


# Ошибка в другом поле: форма возвращается с теми же фото в том же порядке
def test_photos_survive_error_in_other_field(client: TestClient) -> None:
    trade_point_id = seller_with_approved_trade_point(client)
    photo_ids = [new_photo_id(), new_photo_id()]
    avatar_id = new_photo_id()

    product = add_product(client, trade_point_id, photo_ids=photo_ids, price="дорого")
    trade_point = _edit_trade_point(
        client, trade_point_id, photo_ids=photo_ids, avatar_photo_id=avatar_id, inn="123"
    )

    assert product.status_code == trade_point.status_code == 400
    assert _form_photo_ids(product.text) == photo_ids
    assert _form_photo_ids(trade_point.text) == photo_ids
    assert f'name="avatar_photo_id" value="{avatar_id}"' in trade_point.text
    assert f"/account/media/photos/{avatar_id}/small.webp" in trade_point.text


# Подделанная форма с тысячей id не рисует тысячу плиток
def test_form_shows_limited_number_of_tiles(client: TestClient) -> None:
    trade_point_id = seller_with_approved_trade_point(client)

    response = add_product(
        client, trade_point_id, photo_ids=[str(uuid.uuid4()) for _ in range(500)] + ["<script>"]
    )

    assert response.status_code == 400
    assert len(_form_photo_ids(response.text)) == 20


def test_new_photo_sends_approved_product_to_moderation(client: TestClient) -> None:
    trade_point_id = seller_with_approved_trade_point(client)
    first, second = new_photo_id(), new_photo_id()
    product_id = product_id_from(add_product(client, trade_point_id, photo_ids=[first, second]))
    query(
        "UPDATE products SET moderation_status = 'approved', updated_at = now() - interval '1 day'"
    )
    _, requested_at, updated_at = _moderation("products", product_id)

    # Сменить главное — сразу, без проверки; дата изменения — новая
    reordered = _edit_product(client, trade_point_id, product_id, photo_ids=[second, first])
    assert "notice=product_saved" in reordered.headers["location"]
    assert _product_photos(product_id) == [second, first]
    status, _, updated_later = _moderation("products", product_id)
    assert status == "approved"
    assert updated_later > updated_at

    # Убрать — тоже
    removed = _edit_product(client, trade_point_id, product_id, photo_ids=[second])
    assert "notice=product_saved" in removed.headers["location"]
    assert _moderation("products", product_id)[0] == "approved"

    # Новое фото — снова на проверку
    added = _edit_product(client, trade_point_id, product_id, photo_ids=[new_photo_id(), second])
    assert "notice=product_resubmitted" in added.headers["location"]
    status, requested_later, _ = _moderation("products", product_id)
    assert status == "pending"
    assert requested_later > requested_at


def test_same_photo_can_stand_at_two_products(client: TestClient) -> None:
    trade_point_id = seller_with_approved_trade_point(client)
    photo_id = new_photo_id()
    first_id = product_id_from(add_product(client, trade_point_id, photo_ids=[photo_id]))
    second_id = product_id_from(add_product(client, trade_point_id, photo_ids=[photo_id]))

    _edit_product(client, trade_point_id, first_id, photo_ids=[new_photo_id()])

    assert _product_photos(second_id) == [photo_id]


# Фото точки и аватарка


def test_trade_point_is_saved_with_photos_and_avatar(seller: TestClient) -> None:
    photo_ids = [new_photo_id(), new_photo_id()]
    avatar_id = new_photo_id(512, 512)

    response = create_trade_point(seller, photo_ids=photo_ids, avatar_photo_id=avatar_id)

    trade_point_id = trade_point_id_from(response)
    assert _trade_point_photos(trade_point_id) == photo_ids
    page = seller.get(f"/account/points/{trade_point_id}").text
    assert f'<img class="trade-point-avatar " src="/account/media/photos/{avatar_id}/small.webp"' in page
    for photo_id in photo_ids:
        assert f'href="/account/media/photos/{photo_id}/large.webp"' in page
    edit_page = seller.get(f"/account/points/{trade_point_id}/edit").text
    assert _form_photo_ids(edit_page) == photo_ids
    assert f'name="avatar_photo_id" value="{avatar_id}"' in edit_page


def test_trade_point_without_avatar_shows_letter(seller: TestClient) -> None:
    trade_point_id = trade_point_id_from(create_trade_point(seller, name="«Обувь на Мытном»"))

    page = seller.get(f"/account/points/{trade_point_id}").text

    assert re.search(r'<span class="trade-point-avatar " aria-hidden="true">О</span>', page)


def test_photos_are_optional_only_for_home_based_point(seller: TestClient) -> None:
    store = create_trade_point(seller, photo_ids=[])
    stall = create_trade_point(seller, kind="market_stall", photo_ids=[])
    home = create_trade_point(seller, kind="home_based", address="", photo_ids=[])

    assert store.status_code == stall.status_code == 400
    assert "Добавьте хотя бы одно фото" in store.text
    assert home.status_code == 303
    assert "photo-strip" not in seller.get(home.headers["location"]).text


def test_avatar_must_be_square(seller: TestClient) -> None:
    response = create_trade_point(seller, avatar_photo_id=new_photo_id(800, 600))

    assert response.status_code == 400
    assert "Аватарка должна быть квадратной" in response.text
    assert query("SELECT id FROM trade_points") == []


def test_new_avatar_is_checked_and_removed_avatar_is_not(client: TestClient) -> None:
    trade_point_id = seller_with_approved_trade_point(client)

    added = _edit_trade_point(client, trade_point_id, avatar_photo_id=new_photo_id(512, 512))
    assert "notice=trade_point_resubmitted" in added.headers["location"]
    assert _moderation("trade_points", trade_point_id)[0] == "pending"

    set_trade_point_status(trade_point_id, "approved")
    removed = _edit_trade_point(client, trade_point_id, avatar_photo_id="")
    assert "notice=trade_point_saved" in removed.headers["location"]
    assert _moderation("trade_points", trade_point_id)[0] == "approved"
    assert query("SELECT avatar_photo_id FROM trade_points") == [{"avatar_photo_id": None}]


def test_new_trade_point_photo_is_checked_and_order_is_not(client: TestClient) -> None:
    trade_point_id = seller_with_approved_trade_point(client)
    first, second = own_photo_id(), new_photo_id()

    added = _edit_trade_point(client, trade_point_id, photo_ids=[first, second])
    assert "notice=trade_point_resubmitted" in added.headers["location"]
    set_trade_point_status(trade_point_id, "approved")
    reordered = _edit_trade_point(client, trade_point_id, photo_ids=[second, first])

    assert "notice=trade_point_saved" in reordered.headers["location"]
    assert _trade_point_photos(trade_point_id) == [second, first]


# Записи, созданные до появления фото, работают; фото попросит сохранение
def test_old_records_without_photos_still_work(client: TestClient) -> None:
    trade_point_id = seller_with_approved_trade_point(client)
    product_id = product_id_from(add_product(client, trade_point_id))
    query("DELETE FROM product_photos")
    query("DELETE FROM trade_point_photos")

    page = client.get(f"/account/points/{trade_point_id}")
    edit_page = client.get(f"/account/points/{trade_point_id}/products/{product_id}/edit")
    saved = _edit_product(client, trade_point_id, product_id, photo_ids=[], price="11 900")

    assert page.status_code == edit_page.status_code == 200
    assert "product-thumbnail--empty" in page.text
    assert _form_photo_ids(edit_page.text) == []
    assert saved.status_code == 400
    assert "Добавьте хотя бы одно фото" in saved.text


# Вместе с товаром и точкой исчезают ссылки на фото, сами фото — нет: их
# сотрёт уборка (test_photo_cleanup.py)
def test_deleting_product_and_point_keeps_photo_records(client: TestClient) -> None:
    trade_point_id = seller_with_approved_trade_point(client)
    product_id = product_id_from(add_product(client, trade_point_id, photo_ids=[new_photo_id()]))
    token = {"csrf_token": csrf_token_from(client, "/account/settings")}

    client.post(f"/account/points/{trade_point_id}/products/{product_id}/delete", data=token)
    assert query("SELECT photo_id FROM product_photos") == []
    client.post(f"/account/points/{trade_point_id}/delete", data=token)

    assert query("SELECT id FROM trade_points") == []
    assert query("SELECT photo_id FROM trade_point_photos") == []
    assert len(query("SELECT id FROM photos")) == 2


# Страница формы: скрипту нужны числа и тексты, без него — честная подсказка
def test_form_gives_rules_and_texts_to_script(client: TestClient) -> None:
    trade_point_id = seller_with_approved_trade_point(client)

    html = client.get(f"/account/points/{trade_point_id}/products/new").text
    scripts = parse_page(html).scripts

    assert 'data-min-count="1" data-max-count="5" data-max-side="1600" data-min-short-side="400"' in html
    assert (
        '<p data-code="PHOTOS_TOO_SMALL">Фото маленькое или слишком вытянутое: нужно от 400 точек'
        in html
    )
    for code in (
        "PHOTOS_FILE_TOO_LARGE",
        "PHOTOS_FILE_UNREADABLE",
        "PHOTOS_TEMPORARILY_UNAVAILABLE",
        "PHOTOS_UPLOAD_LIMIT_REACHED",
        "SELLER_EMAIL_NOT_CONFIRMED",
        "AUTH_LOGIN_REQUIRED",
        "AUTH_ACCOUNT_BLOCKED",
        "CSRF_TOKEN_INVALID",
        "CATALOG_PHOTOS_REQUIRED",
        "CATALOG_TOO_MANY_PHOTOS",
        "PHOTO_NOT_UPLOADED",
    ):
        text = html.split(f'<p data-code="{code}">')[1].split("</p>")[0]
        assert text and text != "Что-то пошло не так. Попробуйте ещё раз", code
    assert "включите JavaScript" in html
    assert any(src and src.endswith("/static/js/photo-uploader.js") for src in scripts)
    # Кадр аватарки — только в форме точки
    assert "data-crop-dialog" not in html
    edit_page = client.get(f"/account/points/{trade_point_id}/edit").text
    assert "data-crop-dialog" in edit_page
    assert 'data-optional-for-kinds="home_based"' in edit_page
    assert "точка скрыта от покупателей и добавлять товары нельзя" in edit_page
