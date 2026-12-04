"""trade point fields

Новые поля точки и товара (модуль catalog):
- у точки: ссылка на сайте (slug, UNIQUE), какие товары продаёт (новые или
  б/у), статус продавца и ИНН, направления — таблица trade_point_categories;
- у товара: состояние (новый или б/у) и отметка маркировки «Честный знак».

Колонки NOT NULL добавляются пустыми, заполняются у существующих строк
и только потом становятся NOT NULL: значения по умолчанию в базе нет,
его задаёт Python. Существующим точкам ссылка придумывается из id:
tochka- и последние 12 шестнадцатеричных цифр — случайная часть uuid7,
поэтому ссылки не совпадут (иначе создание UNIQUE упало бы явно).
Статус продавца, ИНН и направления у существующих точек остаются пустыми:
при следующем сохранении формы они обязательны. Новые значения —
VARCHAR без CHECK и DEFAULT: допустимые значения задаёт Python (StrEnum).

Revision ID: fbbe6b024433
Revises: 9800e564754c
Create Date: 2026-12-04 12:04:48.117462

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'fbbe6b024433'
down_revision: Union[str, Sequence[str], None] = '9800e564754c'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table('trade_point_categories',
    sa.Column('trade_point_id', sa.Uuid(), nullable=False),
    sa.Column('category_id', sa.Uuid(), nullable=False),
    sa.ForeignKeyConstraint(['category_id'], ['product_categories.id'], name=op.f('fk_trade_point_categories_category_id_product_categories')),
    sa.ForeignKeyConstraint(['trade_point_id'], ['trade_points.id'], name=op.f('fk_trade_point_categories_trade_point_id_trade_points'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('trade_point_id', 'category_id', name=op.f('pk_trade_point_categories'))
    )

    # Товары: состояние и отметка маркировки. Все существующие товары — новые
    # и без отметки
    op.add_column('products', sa.Column('condition', sa.Enum('new', 'used', name='itemcondition', native_enum=False, length=None), nullable=True))
    op.add_column('products', sa.Column('has_marking_code', sa.Boolean(), nullable=True))
    op.execute("UPDATE products SET condition = 'new', has_marking_code = false")
    op.alter_column('products', 'condition', nullable=False)
    op.alter_column('products', 'has_marking_code', nullable=False)

    # Точки: ссылка из id и «новые товары»; статус и ИНН пока пусты
    op.add_column('trade_points', sa.Column('slug', sa.String(length=40), nullable=True))
    op.add_column('trade_points', sa.Column('goods_condition', sa.Enum('new', 'used', name='itemcondition', native_enum=False, length=None), nullable=True))
    op.add_column('trade_points', sa.Column('legal_status', sa.Enum('individual_entrepreneur', 'organization', 'self_employed', name='legalstatus', native_enum=False, length=None), nullable=True))
    op.add_column('trade_points', sa.Column('inn', sa.String(length=12), nullable=True))
    op.execute(
        "UPDATE trade_points SET"
        " slug = 'tochka-' || right(replace(id::text, '-', ''), 12),"
        " goods_condition = 'new'"
    )
    op.alter_column('trade_points', 'slug', nullable=False)
    op.alter_column('trade_points', 'goods_condition', nullable=False)
    op.create_unique_constraint(op.f('uq_trade_points_slug'), 'trade_points', ['slug'])


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_constraint(op.f('uq_trade_points_slug'), 'trade_points', type_='unique')
    op.drop_column('trade_points', 'inn')
    op.drop_column('trade_points', 'legal_status')
    op.drop_column('trade_points', 'goods_condition')
    op.drop_column('trade_points', 'slug')
    op.drop_column('products', 'has_marking_code')
    op.drop_column('products', 'condition')
    op.drop_table('trade_point_categories')
