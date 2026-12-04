import uuid
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal

from sqlalchemy import Select, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.modules.auth.domain.user import User
from app.modules.catalog.domain.city import list_city_options
from app.modules.catalog.domain.errors import ModerationItemChanged
from app.modules.catalog.domain.legal_status import LegalStatus
from app.modules.catalog.domain.moderation import (
    ModeratedItemKind,
    ModerationVerdict,
    Moderator,
    ModeratorKind,
    RejectionReason,
    parse_rejection,
)
from app.modules.catalog.domain.moderation_decision import (
    ModerationDecision,
    find_latest_decisions,
    record_approval,
    record_rejection,
)
from app.modules.catalog.domain.moderation_queue import (
    products_awaiting_moderation,
    trade_points_awaiting_moderation,
)
from app.modules.catalog.domain.product import (
    PriceUnit,
    Product,
    find_product_with_trade_point,
    product_moderated_content,
    product_moderation_subject,
)
from app.modules.catalog.domain.product_category import list_category_options
from app.modules.catalog.domain.trade_point import (
    TradePoint,
    TradePointKind,
    find_trade_point,
    trade_point_moderated_content,
    trade_point_moderation_subject,
)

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


# Точка в очереди: проверяемое и то, что помогает его оценить
@dataclass(frozen=True)
class TradePointToCheck:
    id: uuid.UUID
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


# Товар в очереди: проверяемый текст, категория, цена и его точка
# с направлениями — по ним видно, подходит ли товар профилю
@dataclass(frozen=True)
class ProductToCheck:
    id: uuid.UUID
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


def _previous_check(
    decision: ModerationDecision | None, content: dict[str, str | None]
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
        changed_fields=tuple(
            field
            for field, value in content.items()
            if field in decision.checked_content and decision.checked_content[field] != value
        ),
    )


async def _count(session: AsyncSession, statement: Select[TradePoint] | Select[Product]) -> int:
    return await session.scalar(
        select(func.count()).select_from(statement.order_by(None).subquery())
    ) or 0


async def _count_queues(session: AsyncSession) -> QueueCounts:
    return QueueCounts(
        trade_points=await _count(session, trade_points_awaiting_moderation()),
        products=await _count(session, products_awaiting_moderation()),
    )


# Точки на проверке, старые первыми. На одну больше, чтобы понять, есть ли ещё
async def load_trade_point_queue(session: AsyncSession, shown: int) -> TradePointQueue:
    rows = (
        await session.execute(
            trade_points_awaiting_moderation()
            .add_columns(User.email)
            .options(selectinload(TradePoint.categories))
            .limit(shown + 1)
        )
    ).all()
    has_more = len(rows) > shown
    rows = rows[:shown]
    city_names = {city.id: city.name for city in await list_city_options(session)}
    decisions = await find_latest_decisions(
        session, ModeratedItemKind.TRADE_POINT, [trade_point.id for trade_point, _ in rows]
    )
    return TradePointQueue(
        items=tuple(
            TradePointToCheck(
                id=trade_point.id,
                name=trade_point.name,
                slug=trade_point.slug,
                category_names=tuple(category.name for category in trade_point.categories),
                kind=trade_point.kind,
                city_name=city_names.get(trade_point.city_id, ""),
                address=trade_point.address,
                location_details=trade_point.location_details,
                opening_hours_note=trade_point.opening_hours_note,
                description=trade_point.description,
                legal_status=trade_point.legal_status,
                inn=trade_point.inn,
                seller_email=seller_email,
                requested_at=trade_point.moderation_requested_at,
                previous_check=_previous_check(
                    decisions.get(trade_point.id), trade_point_moderated_content(trade_point)
                ),
            )
            for trade_point, seller_email in rows
        ),
        has_more=has_more,
        counts=await _count_queues(session),
    )


# Товары на проверке, старые первыми, вместе с их точкой (и её направлениями)
# и продавцом
async def load_product_queue(session: AsyncSession, shown: int) -> ProductQueue:
    rows = (
        await session.execute(
            products_awaiting_moderation()
            .add_columns(TradePoint, User.email)
            .options(selectinload(TradePoint.categories))
            .limit(shown + 1)
        )
    ).all()
    has_more = len(rows) > shown
    rows = rows[:shown]
    city_names = {city.id: city.name for city in await list_city_options(session)}
    category_names = {category.id: category.name for category in await list_category_options(session)}
    decisions = await find_latest_decisions(
        session, ModeratedItemKind.PRODUCT, [row[0].id for row in rows]
    )
    return ProductQueue(
        items=tuple(
            ProductToCheck(
                id=product.id,
                name=product.name,
                brand=product.brand,
                origin=product.origin,
                description=product.description,
                category_name=category_names.get(product.category_id, ""),
                price=product.price,
                price_unit=product.price_unit,
                has_marking_code=product.has_marking_code,
                trade_point_name=trade_point.name,
                trade_point_kind=trade_point.kind,
                trade_point_category_names=tuple(
                    category.name for category in trade_point.categories
                ),
                city_name=city_names.get(trade_point.city_id, ""),
                seller_email=seller_email,
                requested_at=product.moderation_requested_at,
                previous_check=_previous_check(
                    decisions.get(product.id), product_moderated_content(product)
                ),
            )
            for product, trade_point, seller_email in rows
        ),
        has_more=has_more,
        counts=await _count_queues(session),
    )


# Версия записи из формы — время отправки на проверку в ISO 8601, как его
# показала страница. Не разбирается или без часового пояса — решение
# не применится, как к изменившейся записи
def _parse_requested_at(raw_requested_at: str) -> datetime:
    try:
        requested_at = datetime.fromisoformat(raw_requested_at)
    except ValueError:
        raise ModerationItemChanged() from None
    if requested_at.tzinfo is None:
        raise ModerationItemChanged()
    return requested_at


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
    requested_at = _parse_requested_at(raw_requested_at)
    trade_point = await find_trade_point(
        session, trade_point_id, for_update=True, with_categories=True
    )
    record_approval(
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
    requested_at = _parse_requested_at(raw_requested_at)
    trade_point = await find_trade_point(
        session, trade_point_id, for_update=True, with_categories=True
    )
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
    requested_at = _parse_requested_at(raw_requested_at)
    product, trade_point = await find_product_with_trade_point(
        session, product_id, for_update=True
    )
    record_approval(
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
    requested_at = _parse_requested_at(raw_requested_at)
    product, trade_point = await find_product_with_trade_point(
        session, product_id, for_update=True
    )
    record_rejection(
        session,
        product_moderation_subject(product, trade_point.seller_id),
        rejection,
        requested_at,
        _admin(admin_id),
    )
    await session.commit()
