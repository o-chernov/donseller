import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from sqlalchemy import Select, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import joinedload, selectinload

from app.modules.auth.domain.user import User
from app.modules.catalog.domain.errors import ModerationItemChanged
from app.modules.catalog.domain.legal_status import LegalStatus
from app.modules.catalog.domain.moderation import (
    PHOTOS_CONTENT_KEY,
    ModeratedContent,
    ModeratedItemKind,
    ModerationVerdict,
    Moderator,
    ModeratorKind,
    RejectionReason,
    find_new_photo_ids,
    parse_rejection,
)
from app.modules.catalog.domain.moderation_decision import (
    ModerationDecision,
    find_latest_decisions,
    record_approval,
    record_rejection,
)
from app.modules.catalog.domain.moderation_queue import (
    count_trade_points_waiting_for_city,
    products_awaiting_moderation,
    trade_points_awaiting_moderation,
)
from app.modules.catalog.domain.opinion_settings import ReviewModels
from app.modules.catalog.domain.photo_access import (
    has_approved_placement,
    is_photo_awaiting_moderation,
    late_photo_reviews,
)
from app.modules.catalog.domain.photo_publication import PhotoPublication, request_publication
from app.modules.catalog.domain.product import (
    PriceUnit,
    Product,
    lock_product_for_moderation,
    product_moderated_content,
    product_moderation_subject,
    product_photos,
)
from app.modules.catalog.domain.product_category import (
    ProductCategory,
    list_category_options,
)
from app.modules.catalog.domain.storefront_banner import (
    StorefrontBanner,
    banner_moderated_content,
    banner_moderation_subject,
    banners_awaiting_moderation,
    lock_banner_for_moderation,
)
from app.modules.catalog.domain.trade_point import (
    TradePoint,
    TradePointKind,
    lock_trade_point_for_moderation,
    trade_point_details,
    trade_point_moderated_content,
    trade_point_moderation_subject,
)
from app.modules.management_app.features.moderation.opinions import OpinionPanel, opinion_panel
from app.modules.photos.domain.photo import Photo, PhotoView, photo_view

# Раздел админа «Проверка»: очередь точек и товаров, которые ждут решения,
# и сами решения. Что попадает в очередь и как применяется решение — правила
# catalog; здесь — сценарий админа. Наружу — только неизменяемые объекты
# страницы, сущности из базы из сервиса не выходят

# Очередь растёт порциями по 50: «Показать ещё 50». Сколько записей показать,
# выравнивает core/show_more.py
QUEUE_PORTION_SIZE = 50


# Прошлая проверка записи: решение, причина и какие поля изменились с тех пор
# (по копии в журнале). Помогает перепроверить исправленное
@dataclass(frozen=True)
class PreviousCheck:
    verdict: ModerationVerdict
    reason: RejectionReason | None
    comment: str | None
    decided_at: datetime
    changed_fields: tuple[str, ...]
    # В копии есть все проверяемые поля. Нет — проверка была до новых полей
    # (например, города), и «ничего не изменилось» значит только «из записанного»
    is_complete: bool


# Фото на проверке. Новое — его не было, когда запись проверяли в прошлый раз:
# с него и начинают смотреть
@dataclass(frozen=True)
class PhotoToCheck:
    view: PhotoView | None
    is_new: bool
    review_requested_at: datetime | None = None


# Точка в очереди: проверяемое и то, что помогает его оценить
@dataclass(frozen=True)
class TradePointToCheck:
    id: uuid.UUID
    avatar: PhotoToCheck | None
    photos: tuple[PhotoToCheck, ...]
    name: str
    slug: str
    # Направления — названия категорий в порядке списка
    category_names: tuple[str, ...]
    kind: TradePointKind
    city_name: str
    address: str | None
    location_details: str | None
    opening_hours_note: str | None
    description: str | None
    # Пусты только у точек, созданных до этих полей
    legal_status: LegalStatus | None
    inn: str | None
    seller_email: str
    # Время отправки на проверку — оно же версия, о которой решение
    requested_at: datetime
    previous_check: PreviousCheck | None


# Товар в очереди: проверяемые фото и текст, категория, цена и его точка
# с направлениями — по ним видно, подходит ли товар профилю
@dataclass(frozen=True)
class ProductToCheck:
    id: uuid.UUID
    photos: tuple[PhotoToCheck, ...]
    name: str
    brand: str | None
    origin: str | None
    description: str | None
    category_name: str
    price: Decimal
    price_unit: PriceUnit
    # Продавец отметил код маркировки «Честный знак»
    has_marking_code: bool
    trade_point_name: str
    trade_point_kind: TradePointKind
    trade_point_category_names: tuple[str, ...]
    city_name: str
    seller_email: str
    requested_at: datetime
    previous_check: PreviousCheck | None


# Сколько записей ждёт решения — числа на вкладках
@dataclass(frozen=True)
class QueueCounts:
    trade_points: int
    products: int
    banners: int
    delayed_photos: int
    # Точки в неподключённых городах: в очередь попадут после «Начать набор».
    # Без этого числа пустая очередь удивляла бы
    trade_points_waiting_for_city: int


@dataclass(frozen=True)
class TradePointQueue:
    items: tuple[TradePointToCheck, ...]
    # Есть ли записи дальше — тогда нужна кнопка «Показать ещё 50»
    has_more: bool
    counts: QueueCounts


@dataclass(frozen=True)
class ProductQueue:
    items: tuple[ProductToCheck, ...]
    has_more: bool
    counts: QueueCounts
    opinions: OpinionPanel


@dataclass(frozen=True)
class BannerToCheck:
    """Версия афиши в очереди. Номер для покупателей проверяется отдельно."""

    id: uuid.UUID
    trade_point_name: str
    name: str
    photo: PhotoToCheck
    starts_at: datetime
    ends_at: datetime
    product_id: uuid.UUID | None
    category_id: uuid.UUID | None
    target_name: str
    requested_at: datetime
    previous_check: PreviousCheck | None


@dataclass(frozen=True)
class BannerQueue:
    items: tuple[BannerToCheck, ...]
    has_more: bool
    counts: QueueCounts


async def load_banner_queue(session: AsyncSession, shown: int) -> BannerQueue:
    """Для AdminDep загрузить порцию banners_awaiting_moderation и прошлые решения.

    Фотографии и предыдущие решения выбирать сразу для порции.
    Только чтение.
    """
    rows = (await session.execute(
        banners_awaiting_moderation()
        .outerjoin(Product, Product.id == StorefrontBanner.product_id)
        .outerjoin(ProductCategory, ProductCategory.id == StorefrontBanner.category_id)
        .add_columns(TradePoint.name, Product.name, ProductCategory.name)
        .options(joinedload(StorefrontBanner.photo)).limit(shown + 1)
    )).all()
    decisions = await find_latest_decisions(
        session, ModeratedItemKind.STOREFRONT_BANNER, [row[0].id for row in rows[:shown]]
    )
    items = []
    for banner, point_name, product_name, category_name in rows[:shown]:
        content = banner_moderated_content(banner)
        decision = decisions.get(banner.id)
        items.append(BannerToCheck(
            id=banner.id, trade_point_name=point_name, name=banner.title,
            photo=_photo_to_check(banner.photo, _unseen_photo_ids(decision, content)),
            starts_at=banner.starts_at, ends_at=banner.ends_at, product_id=banner.product_id,
            category_id=banner.category_id, target_name=product_name or category_name,
            requested_at=banner.moderation_requested_at, previous_check=_previous_check(decision, content),
        ))
    return BannerQueue(tuple(items), len(rows) > shown, await _count_queues(session))


# Какие фото проверяющий ещё не видел. Первая проверка — новое всё, и метки
# не нужны. В решениях до появления фото их нет, сравнить не с чем
def _unseen_photo_ids(
    decision: ModerationDecision | None, content: ModeratedContent
) -> frozenset[str]:
    if decision is None or PHOTOS_CONTENT_KEY not in decision.checked_content:
        return frozenset()
    return find_new_photo_ids(decision.checked_content, content)


def _photo_to_check(photo: Photo, unseen_photo_ids: frozenset[str]) -> PhotoToCheck:
    if photo.withdrawn_at is not None:
        return PhotoToCheck(view=None, is_new=False)
    return PhotoToCheck(
        view=photo_view(photo), is_new=str(photo.id) in unseen_photo_ids,
        review_requested_at=photo.review_requested_at,
    )


async def load_late_reviews(session: AsyncSession, shown: int) -> tuple[PhotoToCheck, ...]:
    """Показать поздние сигналы отдельно от очереди заявок."""
    photos = await session.scalars(
        late_photo_reviews().order_by(Photo.review_requested_at, Photo.id).limit(shown)
    )
    return tuple(_photo_to_check(photo, frozenset()) for photo in photos)


def _previous_check(
    decision: ModerationDecision | None, content: ModeratedContent
) -> PreviousCheck | None:
    if decision is None:
        return None
    # Сравниваются только поля, которые есть в копии: в старых решениях нет
    # полей, добавленных позже (ссылка, направления, ИНН), и это не правка
    return PreviousCheck(
        verdict=decision.verdict,
        reason=decision.reason,
        comment=decision.comment,
        decided_at=decision.created_at,
        changed_fields=tuple(dict.fromkeys(
            "city" if field == "city_id" else field
            for field, value in content.items()
            if field in decision.checked_content and decision.checked_content[field] != value
        )),
        is_complete=all(field in decision.checked_content for field in content),
    )


async def _count(session: AsyncSession, statement: Select[TradePoint] | Select[Product] | Select[StorefrontBanner]) -> int:
    return await session.scalar(
        select(func.count()).select_from(statement.order_by(None).subquery())
    ) or 0


async def _count_queues(session: AsyncSession) -> QueueCounts:
    # Видно и остановку воркера, при которой ещё не было ни одной попытки.
    now = datetime.now(UTC)
    overdue = now - timedelta(minutes=15)
    return QueueCounts(
        delayed_photos=await session.scalar(
            select(func.count()).select_from(PhotoPublication)
            .where(
                (PhotoPublication.failures > 0)
                | ((PhotoPublication.created_at < overdue) & (PhotoPublication.next_attempt_at <= now))
            )
        ) or 0,
        trade_points=await _count(session, trade_points_awaiting_moderation()),
        products=await _count(session, products_awaiting_moderation()),
        banners=await _count(session, banners_awaiting_moderation()),
        trade_points_waiting_for_city=await count_trade_points_waiting_for_city(session),
    )


def _trade_point_to_check(
    trade_point: TradePoint,
    seller_email: str,
    decision: ModerationDecision | None,
) -> TradePointToCheck:
    content = trade_point_moderated_content(trade_point)
    unseen_photo_ids = _unseen_photo_ids(decision, content)
    return TradePointToCheck(
        id=trade_point.id,
        avatar=(
            _photo_to_check(trade_point.avatar, unseen_photo_ids)
            if trade_point.avatar is not None
            else None
        ),
        photos=tuple(
            _photo_to_check(link.photo, unseen_photo_ids) for link in trade_point.photo_links
        ),
        name=trade_point.name,
        slug=trade_point.slug,
        category_names=tuple(category.name for category in trade_point.categories),
        kind=trade_point.kind,
        city_name=trade_point.city.name,
        address=trade_point.address,
        location_details=trade_point.location_details,
        opening_hours_note=trade_point.opening_hours_note,
        description=trade_point.description,
        legal_status=trade_point.legal_status,
        inn=trade_point.inn,
        seller_email=seller_email,
        requested_at=trade_point.moderation_requested_at,
        previous_check=_previous_check(decision, content),
    )


# Точки на проверке, старые первыми. На одну больше, чтобы понять, есть ли ещё
async def load_trade_point_queue(session: AsyncSession, shown: int) -> TradePointQueue:
    rows = (
        await session.execute(
            trade_points_awaiting_moderation()
            .add_columns(User.email)
            .options(*trade_point_details())
            .limit(shown + 1)
        )
    ).all()
    has_more = len(rows) > shown
    rows = rows[:shown]
    decisions = await find_latest_decisions(
        session, ModeratedItemKind.TRADE_POINT, [trade_point.id for trade_point, _ in rows]
    )
    return TradePointQueue(
        items=tuple(
            _trade_point_to_check(trade_point, seller_email, decisions.get(trade_point.id))
            for trade_point, seller_email in rows
        ),
        has_more=has_more,
        counts=await _count_queues(session),
    )


def _product_to_check(
    product: Product,
    trade_point: TradePoint,
    seller_email: str,
    category_name: str,
    decision: ModerationDecision | None,
) -> ProductToCheck:
    content = product_moderated_content(product)
    unseen_photo_ids = _unseen_photo_ids(decision, content)
    return ProductToCheck(
        id=product.id,
        photos=tuple(_photo_to_check(link.photo, unseen_photo_ids) for link in product.photo_links),
        name=product.name,
        brand=product.brand,
        origin=product.origin,
        description=product.description,
        category_name=category_name,
        price=product.price,
        price_unit=product.price_unit,
        has_marking_code=product.has_marking_code,
        trade_point_name=trade_point.name,
        trade_point_kind=trade_point.kind,
        trade_point_category_names=tuple(category.name for category in trade_point.categories),
        city_name=trade_point.city.name,
        seller_email=seller_email,
        requested_at=product.moderation_requested_at,
        previous_check=_previous_check(decision, content),
    )


# Товары на проверке, старые первыми, вместе с фото, их точкой (и её
# направлениями) и продавцом
async def load_product_queue(session: AsyncSession, shown: int, models: ReviewModels) -> ProductQueue:
    rows = (
        await session.execute(
            products_awaiting_moderation()
            .add_columns(TradePoint, User.email)
            .options(
                product_photos(),
                selectinload(TradePoint.categories),
                selectinload(TradePoint.city),
            )
            .limit(shown + 1)
        )
    ).all()
    has_more = len(rows) > shown
    rows = rows[:shown]
    category_names = {category.id: category.name for category in await list_category_options(session)}
    decisions = await find_latest_decisions(
        session, ModeratedItemKind.PRODUCT, [row[0].id for row in rows]
    )
    return ProductQueue(
        opinions=await opinion_panel(session, [row[0] for row in rows], models),
        items=tuple(
            _product_to_check(
                product,
                trade_point,
                seller_email,
                category_names.get(product.category_id, ""),
                decisions.get(product.id),
            )
            for product, trade_point, seller_email in rows
        ),
        has_more=has_more,
        counts=await _count_queues(session),
    )


# Версия записи из формы — время отправки на проверку в ISO 8601, как его
# показала страница. Не разбирается или без часового пояса — решение
# не применится, как к изменившейся записи
def parse_requested_at(raw_requested_at: str) -> datetime:
    try:
        requested_at = datetime.fromisoformat(raw_requested_at)
    except ValueError:
        raise ModerationItemChanged() from None
    if requested_at.tzinfo is None:
        raise ModerationItemChanged()
    return requested_at


async def dismiss_photo_risk(
    session: AsyncSession, photo_id: uuid.UUID | None, raw_requested_at: str,
) -> None:
    """Снять только просмотренный сигнал. Решение о заявке остаётся отдельным."""
    requested_at = parse_requested_at(raw_requested_at)
    photo = await session.scalar(
        select(Photo).where(Photo.id == photo_id, Photo.review_requested_at == requested_at)
        .with_for_update(key_share=True)
    )
    if photo is None or not await is_photo_awaiting_moderation(session, photo.id):
        raise ModerationItemChanged()
    photo.review_requested_at = None
    # Сигнал мог остановить доставку между одобрением и последним размером.
    if photo.awaiting_delivery and photo.uploaded_by and await has_approved_placement(
        session, photo.id, photo.uploaded_by,
    ):
        await request_publication(session, photo.id, datetime.now(UTC))
    await session.commit()


def _admin(admin_id: uuid.UUID) -> Moderator:
    return Moderator(kind=ModeratorKind.ADMIN, admin_id=admin_id)


# Решения админа. Строка записи заблокирована до конца транзакции: продавец
# не сохранит правку посреди решения, второй админ не решит одновременно —
# он дождётся первого и увидит уже решённую запись. Повтор того же решения
# (двойной клик) ничего не меняет


async def approve_trade_point(
    session: AsyncSession,
    admin_id: uuid.UUID,
    trade_point_id: uuid.UUID | None,
    raw_requested_at: str,
) -> None:
    requested_at = parse_requested_at(raw_requested_at)
    trade_point = await lock_trade_point_for_moderation(session, trade_point_id)
    await record_approval(
        session, trade_point_moderation_subject(trade_point), requested_at, _admin(admin_id)
    )
    await session.commit()


async def reject_trade_point(
    session: AsyncSession,
    admin_id: uuid.UUID,
    trade_point_id: uuid.UUID | None,
    raw_requested_at: str,
    raw_reason: str,
    raw_comment: str,
) -> None:
    rejection = parse_rejection(ModeratedItemKind.TRADE_POINT, raw_reason, raw_comment)
    requested_at = parse_requested_at(raw_requested_at)
    trade_point = await lock_trade_point_for_moderation(session, trade_point_id)
    record_rejection(
        session,
        trade_point_moderation_subject(trade_point),
        rejection,
        requested_at,
        _admin(admin_id),
    )
    await session.commit()


async def approve_product(
    session: AsyncSession,
    admin_id: uuid.UUID,
    product_id: uuid.UUID | None,
    raw_requested_at: str,
) -> None:
    requested_at = parse_requested_at(raw_requested_at)
    product, trade_point = await lock_product_for_moderation(session, product_id)
    await record_approval(
        session,
        product_moderation_subject(product, trade_point.seller_id),
        requested_at,
        _admin(admin_id),
    )
    await session.commit()


async def reject_product(
    session: AsyncSession,
    admin_id: uuid.UUID,
    product_id: uuid.UUID | None,
    raw_requested_at: str,
    raw_reason: str,
    raw_comment: str,
) -> None:
    rejection = parse_rejection(ModeratedItemKind.PRODUCT, raw_reason, raw_comment)
    requested_at = parse_requested_at(raw_requested_at)
    product, trade_point = await lock_product_for_moderation(session, product_id)
    record_rejection(
        session,
        product_moderation_subject(product, trade_point.seller_id),
        rejection,
        requested_at,
        _admin(admin_id),
    )
    await session.commit()


async def approve_banner(
    session: AsyncSession,
    admin_id: uuid.UUID,
    banner_id: uuid.UUID | None,
    raw_requested_at: str,
) -> None:
    """Вызвать lock_banner_for_moderation и record_approval для проверенной версии.

    Использовать parse_requested_at, banner_moderation_subject и _admin.
    Неверная версия или потеря цели дают ModerationItemChanged. Статус и
    журнал фиксировать одним commit. Повтор не пишет решение или событие.
    """
    requested_at = parse_requested_at(raw_requested_at)
    banner, seller_id = await lock_banner_for_moderation(session, banner_id)
    await record_approval(session, banner_moderation_subject(banner, seller_id), requested_at, _admin(admin_id))
    await session.commit()


async def reject_banner(
    session: AsyncSession,
    admin_id: uuid.UUID,
    banner_id: uuid.UUID | None,
    raw_requested_at: str,
    raw_reason: str,
    raw_comment: str,
) -> None:
    """Проверить отказ через parse_rejection для вида афиши либо ValidationFailed.

    Те же блокировки и проверка версии, что при одобрении. Вызвать
    record_rejection и завершить транзакцию. Писем о товаре и точке нет.
    """
    requested_at = parse_requested_at(raw_requested_at)
    rejection = parse_rejection(ModeratedItemKind.STOREFRONT_BANNER, raw_reason, raw_comment)
    banner, seller_id = await lock_banner_for_moderation(session, banner_id)
    record_rejection(session, banner_moderation_subject(banner, seller_id), rejection, requested_at, _admin(admin_id))
    await session.commit()
