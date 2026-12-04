import uuid
from collections.abc import Sequence
from dataclasses import dataclass

from sqlalchemy import ForeignKey, String, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column
from uuid6 import uuid7

from app.core.database import Base
from app.core.errors import ValidationFailed
from app.modules.catalog.domain.errors import CategoryRequired

# Категории товаров. Сейчас короткий список верхнего уровня (заполняет
# миграция). Таблица уже готова к дереву: подкатегория — строка с parent_id.
# Когда дерево появится, товар будет относиться только к конечной категории —
# это правило добавится сюда, таблица товаров не изменится


class ProductCategory(Base):
    __tablename__ = "product_categories"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid7)
    parent_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("product_categories.id"))
    name: Mapped[str] = mapped_column(String(100))
    # Порядок в списке: сначала то, за чем едут посмотреть лично
    position: Mapped[int]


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
