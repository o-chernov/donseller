import uuid
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from enum import StrEnum

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.identifiers import parse_uuid
from app.core.show_more import normalize_shown
from app.core.text_input import clean_single_line, search_key
from app.modules.catalog.domain.active_trade_point import (
    DirectionProgress,
    find_direction_progress,
)
from app.modules.catalog.domain.errors import ProductNotFound
from app.modules.catalog.domain.legal_status import LegalStatus
from app.modules.catalog.domain.moderation import ModeratedItemKind, ModerationStatus
from app.modules.catalog.domain.moderation_decision import (
    RejectionNotice,
    find_rejection_notice,
    find_rejection_notices,
)
from app.modules.catalog.domain.opening_hours import WeeklyHours
from app.modules.catalog.domain.photo_access import retryable_photos
from app.modules.catalog.domain.product import (
    Availability,
    PriceUnit,
    Product,
    Visibility,
    count_point_products,
    delete_product,
    find_point_product,
    parse_availability,
    parse_visibility,
    product_photos,
    set_availability,
    set_visibility,
)
from app.modules.catalog.domain.product_category import CategoryOption, list_category_options
from app.modules.catalog.domain.trade_point import (
    PaymentMethod,
    TradePoint,
    TradePointKind,
    can_add_products,
    can_open_trade_point,
    count_seller_trade_points,
    find_first_trade_point_id,
    find_seller_trade_point,
    is_waiting_for_city,
)
from app.modules.photos.domain.photo import Photo, PhotoView, photo_view
from app.modules.seller_app.features.my_trade_point import (
    storefront as storefront_panel,
)
from app.modules.seller_campaigns.domain.campaign_award import find_campaigns_with_inn
from app.modules.seller_campaigns.domain.campaign_summary import (
    CampaignSummary,
    PlacesLine,
    SellerAward,
    find_public_campaigns,
    find_seller_awards,
)
from app.modules.tariffs.domain.tariff import find_seller_tariff

# «Моя точка»: шапка точки, фильтр и товары, быстрые действия в строке товара
# (есть / нет, скрыть / показать, удалить). Наружу — только неизменяемые
# объекты страницы, сущности из базы из сервиса не выходят

# Список товаров растёт порциями по 50: «Показать ещё 50». Сколько товаров
# показать, выравнивает core/show_more.py
PRODUCTS_PORTION_SIZE = 50
SEARCH_MAX_LENGTH = 100


# Фильтр списка товаров. Неизвестные значения из адреса — «все»
@dataclass(frozen=True)
class ProductFilters:
    search: str = ""
    category_id: uuid.UUID | None = None
    availability: Availability | None = None
    moderation_status: ModerationStatus | None = None
    visibility: Visibility | None = None
    shown: int = PRODUCTS_PORTION_SIZE

    @property
    def is_active(self) -> bool:
        return any(
            (
                self.search,
                self.category_id,
                self.availability,
                self.moderation_status,
                self.visibility,
            )
        )

    # Параметры адреса страницы с этим фильтром: для «Показать ещё» и возврата
    # после быстрых действий. Пустые не пишем
    def query_params(self, shown: int | None = None) -> dict[str, str]:
        params: dict[str, str] = {}
        if self.search:
            params["q"] = self.search
        if self.category_id is not None:
            params["category"] = str(self.category_id)
        if self.availability is not None:
            params["availability"] = self.availability.value
        if self.moderation_status is not None:
            params["moderation"] = self.moderation_status.value
        if self.visibility is not None:
            params["visibility"] = self.visibility.value
        shown_count = self.shown if shown is None else shown
        if shown_count != PRODUCTS_PORTION_SIZE:
            params["shown"] = str(shown_count)
        return params


def _enum_or_none[EnumType: StrEnum](enum_type: type[EnumType], raw_value: str | None) -> EnumType | None:
    try:
        return enum_type(raw_value) if raw_value else None
    except ValueError:
        return None


def parse_filters(
    *,
    search: str | None,
    category: str | None,
    availability: str | None,
    moderation: str | None,
    visibility: str | None,
    shown: str | None,
) -> ProductFilters:
    return ProductFilters(
        search=clean_single_line(search or "")[:SEARCH_MAX_LENGTH],
        category_id=parse_uuid(category),
        availability=_enum_or_none(Availability, availability),
        moderation_status=_enum_or_none(ModerationStatus, moderation),
        visibility=_enum_or_none(Visibility, visibility),
        shown=normalize_shown(shown, PRODUCTS_PORTION_SIZE),
    )


class PhotoState(StrEnum):
    PUBLISHING = "publishing"
    WITHDRAWN = "withdrawn"


def _photo_state(photos: list[Photo], status: ModerationStatus) -> PhotoState | None:
    if any(photo.withdrawn_at is not None for photo in photos):
        return PhotoState.WITHDRAWN
    if status == ModerationStatus.APPROVED and any(photo.needs_publication for photo in photos):
        return PhotoState.PUBLISHING
    return None


# Шапка точки
@dataclass(frozen=True)
class TradePointCard:
    id: uuid.UUID
    photo_state: PhotoState | None
    # Нет аватарки — шаблон рисует круг с первой буквой названия
    avatar: PhotoView | None
    # По порядку, первое — главное
    photos: tuple[PhotoView, ...]
    name: str
    slug: str
    # Направления — названия категорий в порядке списка
    category_names: tuple[str, ...]
    kind: TradePointKind
    city_name: str
    # «в Горловке» — для текстов об ожидании города и об акциях
    city_prepositional_name: str
    # Город ещё не подключён: точка ждёт — не попадает в «Проверку»,
    # товары добавить нельзя
    is_waiting_for_city: bool
    address: str | None
    location_details: str | None
    opening_hours: WeeklyHours
    opening_hours_note: str | None
    payment_methods: tuple[PaymentMethod, ...]
    description: str | None
    # Пусты только у точек, созданных до этих полей
    legal_status: LegalStatus | None
    inn: str | None
    moderation_status: ModerationStatus
    moderation_requested_at: datetime
    # Причина отказа, если точка отклонена и решение есть в журнале
    rejection: RejectionNotice | None
    # Места продавца в акциях — значки у точки. Место — за продавцом,
    # поэтому значок виден у каждой его точки
    badges: tuple[SellerAward, ...]


# Строка товара в списке
@dataclass(frozen=True)
class ProductRow:
    id: uuid.UUID
    photo_state: PhotoState | None
    # По порядку, первое — главное; пусто только у старых товаров
    photos: tuple[PhotoView, ...]
    name: str
    category_name: str
    brand: str | None
    origin: str | None
    # Начало описания показывает строка; пусто только у старых товаров
    description: str | None
    price: Decimal
    price_unit: PriceUnit
    availability: Availability
    is_hidden: bool
    moderation_status: ModerationStatus
    # Причина отказа, если товар отклонён и решение есть в журнале
    rejection: RejectionNotice | None
    # Когда товар менялся в последний раз — в том числе быстрыми действиями
    updated_at: datetime


# Акция в городе точки — как её видит продавец
@dataclass(frozen=True)
class CampaignProgress:
    campaign: CampaignSummary
    # Строки мест, которые подходят точке: её направления и «любое»
    lines: tuple[PlacesLine, ...]
    # Место продавца в этой акции (в любом городе): что обещано при выдаче
    award: SellerAward | None
    # Место на ИНН точки уже у другого аккаунта: одно место — на один ИНН
    is_inn_taken: bool

    @property
    def left(self) -> int:
        return sum(line.left for line in self.lines)


# Путь точки к каталогу: товары по направлениям и акции города. Только
# у одобренной точки в подключённом городе — у остальных своя плашка
@dataclass(frozen=True)
class CatalogProgress:
    directions: tuple[DirectionProgress, ...]
    campaigns: tuple[CampaignProgress, ...]
    # Без ИНН место не выдаётся: одно место — на один ИНН
    has_inn: bool

    # Активна — набрала порог хотя бы в одном направлении
    @property
    def is_active(self) -> bool:
        return any(direction.is_reached for direction in self.directions)

    # Порог направлений точки: одинаковый у всех или «от и до»
    @property
    def min_threshold(self) -> int:
        return min((direction.activity_threshold for direction in self.directions), default=0)

    @property
    def max_threshold(self) -> int:
        return max((direction.activity_threshold for direction in self.directions), default=0)


@dataclass(frozen=True)
class TradePointPage:
    can_retry_photos: bool
    storefront: storefront_panel.StorefrontPanel
    trade_point: TradePointCard
    can_add_products: bool
    # None — точка не одобрена или ждёт город
    catalog_progress: CatalogProgress | None
    # Можно ли открыть ещё одну точку — иначе у кнопки замок «Pro»
    can_open_another_trade_point: bool
    max_trade_points: int
    products: tuple[ProductRow, ...]
    # Есть ли товары дальше — тогда нужна кнопка «Показать ещё 50»
    has_more: bool
    # Всего товаров в точке, без фильтра
    total_products: int
    # Сколько из них отклонено — для плашки над списком
    rejected_products_count: int
    categories: tuple[CategoryOption, ...]
    filters: ProductFilters


async def _catalog_progress(
    session: AsyncSession, trade_point: TradePoint, awards: tuple[SellerAward, ...]
) -> CatalogProgress:
    category_ids = [category.id for category in trade_point.categories]
    award_by_campaign = {award.campaign_id: award for award in awards}
    campaigns = await find_public_campaigns(session, trade_point.city_id)
    campaigns_with_inn = (
        await find_campaigns_with_inn(
            session, trade_point.inn, [campaign.campaign_id for campaign in campaigns]
        )
        if trade_point.inn is not None
        else frozenset()
    )
    return CatalogProgress(
        directions=await find_direction_progress(session, trade_point),
        campaigns=tuple(
            CampaignProgress(
                campaign=campaign,
                lines=campaign.lines_for(category_ids),
                award=award_by_campaign.get(campaign.campaign_id),
                is_inn_taken=(
                    campaign.campaign_id not in award_by_campaign
                    and campaign.campaign_id in campaigns_with_inn
                ),
            )
            for campaign in campaigns
        ),
        has_inn=trade_point.inn is not None,
    )


# Главная точка продавца — первая открытая. С несколькими точками (Pro)
# здесь появится список
async def find_home_trade_point_id(session: AsyncSession, seller_id: uuid.UUID) -> uuid.UUID | None:
    return await find_first_trade_point_id(session, seller_id)


async def load_trade_point_page(
    session: AsyncSession,
    seller_id: uuid.UUID,
    trade_point_id: uuid.UUID | None,
    filters: ProductFilters,
    now: datetime,
) -> TradePointPage:
    trade_point = await find_seller_trade_point(
        session, seller_id, trade_point_id, with_details=True
    )
    categories = await list_category_options(session)
    category_names = {category.id: category.name for category in categories}
    tariff = await find_seller_tariff(session, seller_id)
    open_count = await count_seller_trade_points(session, seller_id)

    # Товары точки по фильтру, сначала новые; на один больше, чтобы понять,
    # есть ли ещё
    statement = select(Product).where(Product.trade_point_id == trade_point.id)
    if filters.search:
        statement = statement.where(
            Product.search_key.contains(search_key(filters.search), autoescape=True)
        )
    if filters.category_id is not None:
        statement = statement.where(Product.category_id == filters.category_id)
    if filters.availability is not None:
        statement = statement.where(Product.availability == filters.availability)
    if filters.moderation_status is not None:
        statement = statement.where(Product.moderation_status == filters.moderation_status)
    if filters.visibility is not None:
        statement = statement.where(Product.is_hidden == (filters.visibility == Visibility.HIDDEN))
    products = list(
        await session.scalars(
            statement.options(product_photos())
            .order_by(Product.created_at.desc(), Product.id.desc())
            .limit(filters.shown + 1)
        )
    )
    shown_products = products[: filters.shown]

    # Причины отказа — только у отклонённых: у остальных журнал не нужен
    trade_point_rejection = None
    if trade_point.moderation_status == ModerationStatus.REJECTED:
        trade_point_rejection = await find_rejection_notice(
            session,
            ModeratedItemKind.TRADE_POINT,
            trade_point.id,
            trade_point.moderation_requested_at,
        )
    product_rejections = await find_rejection_notices(
        session,
        ModeratedItemKind.PRODUCT,
        [
            (product.id, product.moderation_requested_at)
            for product in shown_products
            if product.moderation_status == ModerationStatus.REJECTED
        ],
    )
    total_products = await count_point_products(session, trade_point.id)
    awards = await find_seller_awards(session, seller_id)
    catalog_progress = None
    point_photos = [link.photo for link in trade_point.photo_links]
    if trade_point.avatar is not None:
        point_photos.append(trade_point.avatar)
    point_state = _photo_state(point_photos, trade_point.moderation_status)
    if point_state is None and can_add_products(trade_point):
        catalog_progress = await _catalog_progress(session, trade_point, awards)
    rejected_products_count = (
        await count_point_products(session, trade_point.id, ModerationStatus.REJECTED)
        if total_products
        else 0
    )

    return TradePointPage(
        can_retry_photos=bool(await session.scalar(select(retryable_photos(trade_point.id, seller_id, now).exists()))),
        storefront=await storefront_panel.load_storefront_panel(
            session, trade_point, now, storefront_panel.PHONE_REVEAL_SUMMARY
        ),
        trade_point=TradePointCard(
            id=trade_point.id,
            photo_state=point_state,
            avatar=(
                photo_view(trade_point.avatar)
                if trade_point.avatar is not None and trade_point.avatar.withdrawn_at is None else None
            ),
            photos=tuple(
                photo_view(link.photo) for link in trade_point.photo_links if link.photo.withdrawn_at is None
            ),
            name=trade_point.name,
            slug=trade_point.slug,
            category_names=tuple(category.name for category in trade_point.categories),
            kind=trade_point.kind,
            city_name=trade_point.city.name,
            city_prepositional_name=trade_point.city.prepositional_name,
            is_waiting_for_city=is_waiting_for_city(trade_point),
            address=trade_point.address,
            location_details=trade_point.location_details,
            opening_hours=WeeklyHours.from_json(trade_point.opening_hours),
            opening_hours_note=trade_point.opening_hours_note,
            payment_methods=tuple(PaymentMethod(method) for method in trade_point.payment_methods),
            description=trade_point.description,
            legal_status=trade_point.legal_status,
            inn=trade_point.inn,
            moderation_status=trade_point.moderation_status,
            moderation_requested_at=trade_point.moderation_requested_at,
            rejection=trade_point_rejection,
            badges=awards,
        ),
        can_add_products=can_add_products(trade_point),
        catalog_progress=catalog_progress,
        can_open_another_trade_point=can_open_trade_point(open_count, tariff.limits.max_trade_points),
        max_trade_points=tariff.limits.max_trade_points,
        products=tuple(
            ProductRow(
                id=product.id,
                photo_state=_photo_state([link.photo for link in product.photo_links], product.moderation_status),
                photos=tuple(
                    photo_view(link.photo) for link in product.photo_links if link.photo.withdrawn_at is None
                ),
                name=product.name,
                category_name=category_names.get(product.category_id, ""),
                brand=product.brand,
                origin=product.origin,
                description=product.description,
                price=product.price,
                price_unit=product.price_unit,
                availability=product.availability,
                is_hidden=product.is_hidden,
                moderation_status=product.moderation_status,
                rejection=product_rejections.get(product.id),
                updated_at=product.updated_at,
            )
            for product in shown_products
        ),
        has_more=len(products) > filters.shown,
        total_products=total_products,
        rejected_products_count=rejected_products_count,
        categories=categories,
        filters=filters,
    )


# Быстрые действия ставят переданное значение, а не «переключают»: двойной
# клик ничего не ломает. Проверка не нужна — текст и фото не меняются


async def change_availability(
    session: AsyncSession,
    seller_id: uuid.UUID,
    trade_point_id: uuid.UUID | None,
    product_id: uuid.UUID | None,
    raw_availability: str,
) -> None:
    availability = parse_availability(raw_availability)
    trade_point = await find_seller_trade_point(session, seller_id, trade_point_id)
    product = await find_point_product(session, trade_point.id, product_id, for_update=True)
    set_availability(product, availability)
    await session.commit()


async def change_visibility(
    session: AsyncSession,
    seller_id: uuid.UUID,
    trade_point_id: uuid.UUID | None,
    product_id: uuid.UUID | None,
    raw_visibility: str,
) -> None:
    visibility = parse_visibility(raw_visibility)
    trade_point = await find_seller_trade_point(session, seller_id, trade_point_id)
    product = await find_point_product(session, trade_point.id, product_id, for_update=True)
    set_visibility(product, visibility)
    await session.commit()


# Удалить товар насовсем. Повторное удаление (двойной клик) ничего не делает.
# Возвращает, был ли товар удалён этим вызовом
async def delete_point_product(
    session: AsyncSession,
    seller_id: uuid.UUID,
    trade_point_id: uuid.UUID | None,
    product_id: uuid.UUID | None,
) -> bool:
    trade_point = await find_seller_trade_point(session, seller_id, trade_point_id)
    try:
        product = await find_point_product(session, trade_point.id, product_id, for_update=True)
    except ProductNotFound:
        return False
    await delete_product(session, product)
    await session.commit()
    return True
