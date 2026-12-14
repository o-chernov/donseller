import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from sqlalchemy import ForeignKey, String, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column
from uuid6 import uuid7

from app.core.database import Base
from app.core.errors import ValidationFailed
from app.modules.catalog.domain.errors import ActivityThresholdInvalid, CategoryRequired

# Категории товаров. Сейчас короткий список верхнего уровня (заполняет
# миграция). Таблица уже готова к дереву: подкатегория — строка с parent_id.
# Когда дерево появится, товар будет относиться только к конечной категории —
# это правило добавится сюда, таблица товаров не изменится.
# У каждой категории — порог активной точки: сколько товаров нужно точке
# в этом направлении (active_trade_point.py). Меняет его админ

# Границы порога — от опечатки, а не правило бизнеса
ACTIVITY_THRESHOLD_MIN = 1
ACTIVITY_THRESHOLD_MAX = 100


class ProductCategory(Base):
    __tablename__ = "product_categories"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid7)
    parent_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("product_categories.id"))
    name: Mapped[str] = mapped_column(String(100))
    # Порядок в списке: сначала то, за чем едут посмотреть лично
    position: Mapped[int]
    # Порог активной точки: сколько одобренных товаров с фото нужно точке
    # в этом направлении. Один порог для всех городов; исключение для города,
    # если понадобится, — своя таблица, правило active_trade_point.py
    activity_threshold: Mapped[int]


# Категория для списка выбора в формах и фильтре
@dataclass(frozen=True)
class CategoryOption:
    id: uuid.UUID
    name: str


async def list_category_options(session: AsyncSession) -> tuple[CategoryOption, ...]:
    rows = await session.execute(
        select(ProductCategory.id, ProductCategory.name).order_by(
            ProductCategory.position, ProductCategory.name
        )
    )
    return tuple(CategoryOption(id=category_id, name=name) for category_id, name in rows)


# Категории справочника с этими id, в порядке списка. Каких id нет
# в справочнике, тех нет и в ответе — вызывающий сравнивает число
async def find_categories(
    session: AsyncSession, category_ids: Sequence[uuid.UUID]
) -> list[ProductCategory]:
    if not category_ids:
        return []
    return list(
        await session.scalars(
            select(ProductCategory)
            .where(ProductCategory.id.in_(category_ids))
            .order_by(ProductCategory.position, ProductCategory.name)
        )
    )


# Категория из формы есть в справочнике — иначе ошибка поля «Категория»
async def ensure_category_exists(session: AsyncSession, category_id: uuid.UUID) -> None:
    found = await session.scalar(
        select(ProductCategory.id).where(ProductCategory.id == category_id)
    )
    if found is None:
        raise ValidationFailed([CategoryRequired()])


# Порог направления для раздела админа «Каталог»
@dataclass(frozen=True)
class CategoryThreshold:
    id: uuid.UUID
    name: str
    activity_threshold: int


async def list_category_thresholds(session: AsyncSession) -> tuple[CategoryThreshold, ...]:
    rows = await session.execute(
        select(ProductCategory.id, ProductCategory.name, ProductCategory.activity_threshold).order_by(
            ProductCategory.position, ProductCategory.name
        )
    )
    return tuple(
        CategoryThreshold(id=category_id, name=name, activity_threshold=threshold)
        for category_id, name, threshold in rows
    )


def _threshold_or_none(raw_threshold: str) -> int | None:
    text = raw_threshold.strip()
    if not text.isdecimal() or len(text) > 3:
        return None
    threshold = int(text)
    return threshold if ACTIVITY_THRESHOLD_MIN <= threshold <= ACTIVITY_THRESHOLD_MAX else None


# Пороги из формы: {id категории: строка}. Неверные — одна ошибка
# с названиями направлений, чтобы админ исправил все сразу
def parse_activity_thresholds(
    raw_thresholds: Mapping[uuid.UUID, str], category_names: Mapping[uuid.UUID, str]
) -> dict[uuid.UUID, int]:
    thresholds: dict[uuid.UUID, int] = {}
    wrong_names: list[str] = []
    for category_id, raw_threshold in raw_thresholds.items():
        threshold = _threshold_or_none(raw_threshold)
        if threshold is None:
            wrong_names.append(category_names.get(category_id, ""))
        else:
            thresholds[category_id] = threshold
    if wrong_names:
        raise ValidationFailed(
            [
                ActivityThresholdInvalid(
                    min_threshold=ACTIVITY_THRESHOLD_MIN,
                    max_threshold=ACTIVITY_THRESHOLD_MAX,
                    category_names=", ".join(wrong_names),
                )
            ]
        )
    return thresholds


# Записать пороги. Категорий, которых нет в справочнике, в ответе нет —
# их просто пропускаем. Коммитит вызвавший сервис
async def set_activity_thresholds(
    session: AsyncSession, thresholds: Mapping[uuid.UUID, int]
) -> None:
    if not thresholds:
        return
    categories = await session.scalars(
        select(ProductCategory)
        .where(ProductCategory.id.in_(list(thresholds)))
        .with_for_update(key_share=True)
    )
    for category in categories:
        category.activity_threshold = thresholds[category.id]
