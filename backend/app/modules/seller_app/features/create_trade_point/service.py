import uuid
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.auth.domain.user import User
from app.modules.catalog.domain.opening_hours import WEEKDAYS, DayInput, Weekday
from app.modules.catalog.domain.photo_set import (
    PhotoLimits,
    find_avatar_to_place,
    find_photos_to_place,
)
from app.modules.catalog.domain.product_category import CategoryOption, list_category_options
from app.modules.catalog.domain.trade_point import (
    TradePointInput,
    add_trade_point,
    count_seller_trade_points,
    ensure_slug_free,
    find_trade_point_categories,
    find_trade_point_city,
    parse_trade_point_input,
)
from app.modules.cities.domain.city import CityOption, list_city_options
from app.modules.seller_app.domain.photo_limits import find_photo_limits
from app.modules.seller_app.domain.trade_point_opening import (
    OpeningBlock,
    ensure_can_open,
    find_opening_block,
)
from app.modules.tariffs.domain.tariff import find_seller_tariff

# Открыть торговую точку: только с подтверждённым email и в пределах тарифа.
# Новая точка сразу «на проверке»


# Можно ли открыть точку сейчас — для страницы: форма или объяснение
@dataclass(frozen=True)
class OpeningState:
    block: OpeningBlock | None
    max_trade_points: int


# Форма новой точки: время работы уже заполнено — пн–сб 08:00–17:00,
# воскресенье выходной. Продавцу остаётся поправить своё
# Пустая форма новой точки. Подключён один город — он уже выбран: почти
# все продавцы из него
def new_trade_point_input(cities: tuple[CityOption, ...]) -> TradePointInput:
    connected = [city for city in cities if city.is_connected]
    return TradePointInput(
        city_id=str(connected[0].id) if len(connected) == 1 else "",
        opening_hours=tuple(
            DayInput(is_closed=True)
            if weekday == Weekday.SUN
            else DayInput(opens="08:00", closes="17:00")
            for weekday in WEEKDAYS
        )
    )


async def _find_seller(session: AsyncSession, seller_id: uuid.UUID, *, lock: bool) -> User:
    # С блокировкой — строка продавца закрыта до конца транзакции: два запроса
    # «создать точку» подряд (двойной клик) выполнятся по очереди, и второй
    # увидит уже созданную точку. FOR NO KEY UPDATE не мешает вставкам
    # со ссылкой на пользователя (входы, сессии). populate_existing — свежий
    # статус email, а не прочитанный в начале запроса
    seller = await session.get(
        User,
        seller_id,
        with_for_update={"key_share": True} if lock else None,
        populate_existing=lock,
    )
    if seller is None:
        raise LookupError("продавец не найден")
    return seller


async def find_opening_state(session: AsyncSession, seller_id: uuid.UUID) -> OpeningState:
    seller = await _find_seller(session, seller_id, lock=False)
    tariff = await find_seller_tariff(session, seller_id)
    open_count = await count_seller_trade_points(session, seller_id)
    return OpeningState(
        block=find_opening_block(
            seller.is_email_verified, open_count, tariff.limits.max_trade_points
        ),
        max_trade_points=tariff.limits.max_trade_points,
    )


async def list_form_cities(session: AsyncSession) -> tuple[CityOption, ...]:
    return await list_city_options(session)


# Категории для выбора направлений точки
async def list_form_categories(session: AsyncSession) -> tuple[CategoryOption, ...]:
    return await list_category_options(session)


# Сколько фото нужно и можно в форме точки
async def find_form_photo_limits(session: AsyncSession, seller_id: uuid.UUID) -> PhotoLimits:
    return (await find_photo_limits(session, seller_id)).trade_point


# Сначала условия (email, тариф), потом поля: если открыть точку нельзя,
# продавцу не нужно исправлять форму. Возвращает id новой точки
async def create_trade_point(
    session: AsyncSession, seller_id: uuid.UUID, raw: TradePointInput, now: datetime
) -> uuid.UUID:
    seller = await _find_seller(session, seller_id, lock=True)
    tariff = await find_seller_tariff(session, seller_id)
    open_count = await count_seller_trade_points(session, seller_id)
    ensure_can_open(seller.is_email_verified, open_count, tariff.limits.max_trade_points)

    fields = parse_trade_point_input(raw, await find_form_photo_limits(session, seller_id))
    city = await find_trade_point_city(session, fields.city_id)
    categories = await find_trade_point_categories(session, fields.category_ids)
    photos = await find_photos_to_place(session, seller_id, fields.photo_ids)
    avatar = await find_avatar_to_place(session, seller_id, fields.avatar_photo_id)
    await ensure_slug_free(session, fields.slug, except_trade_point_id=None)
    try:
        # Запись — в точке сохранения (SAVEPOINT). Если ссылку заняла другая
        # точка между проверкой и записью, UNIQUE в базе откатит только
        # запись, а транзакция и загруженные объекты (продавец для страницы)
        # останутся целы. Тогда та же проверка покажет ошибку под полем
        # «Ссылка»; если ссылка свободна, причина другая — ошибка идёт дальше
        async with session.begin_nested():
            trade_point = add_trade_point(
                session, seller_id, fields, city, categories, photos, avatar, now
            )
    except IntegrityError:
        await ensure_slug_free(session, fields.slug, except_trade_point_id=None)
        raise
    await session.commit()
    return trade_point.id
