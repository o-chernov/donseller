"""photos

Фото точек и товаров, аватарка точки:
- photos (модуль photos) — фото: кто загрузил, размер, с какого момента
  нигде не используется. Сами файлы — в хранилище, их адрес строится из id;
- product_photos и trade_point_photos (модуль catalog) — какое фото стоит
  у товара или точки и каким по счёту;
- trade_points.avatar_photo_id — аватарка точки, по желанию.

Существующие строки не меняются: у старых точек и товаров фото нет, его
попросит следующее сохранение формы. Ссылки на photos — без каскада: база
не даст стереть фото, пока оно где-то стоит.

Откат удаляет записи о фото и связи с ними. Файлы в хранилище остаются,
но стирать их уборке будет уже не по чему.

Revision ID: fc9934ae4f9c
Revises: fbbe6b024433
Create Date: 2026-12-07 13:18:43.551591

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'fc9934ae4f9c'
down_revision: Union[str, Sequence[str], None] = 'fbbe6b024433'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table('photos',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('uploaded_by', sa.Uuid(), nullable=True),
    sa.Column('width', sa.Integer(), nullable=False),
    sa.Column('height', sa.Integer(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('unused_since', sa.DateTime(timezone=True), nullable=True),
    sa.ForeignKeyConstraint(['uploaded_by'], ['users.id'], name=op.f('fk_photos_uploaded_by_users'), ondelete='SET NULL'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_photos'))
    )
    op.create_index(op.f('ix_photos_unused_since'), 'photos', ['unused_since'], unique=False)
    op.create_index(op.f('ix_photos_uploaded_by'), 'photos', ['uploaded_by'], unique=False)
    op.create_table('trade_point_photos',
    sa.Column('trade_point_id', sa.Uuid(), nullable=False),
    sa.Column('photo_id', sa.Uuid(), nullable=False),
    sa.Column('position', sa.Integer(), nullable=False),
    sa.ForeignKeyConstraint(['photo_id'], ['photos.id'], name=op.f('fk_trade_point_photos_photo_id_photos')),
    sa.ForeignKeyConstraint(['trade_point_id'], ['trade_points.id'], name=op.f('fk_trade_point_photos_trade_point_id_trade_points'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('trade_point_id', 'photo_id', name=op.f('pk_trade_point_photos'))
    )
    op.create_index(op.f('ix_trade_point_photos_photo_id'), 'trade_point_photos', ['photo_id'], unique=False)
    op.create_table('product_photos',
    sa.Column('product_id', sa.Uuid(), nullable=False),
    sa.Column('photo_id', sa.Uuid(), nullable=False),
    sa.Column('position', sa.Integer(), nullable=False),
    sa.ForeignKeyConstraint(['photo_id'], ['photos.id'], name=op.f('fk_product_photos_photo_id_photos')),
    sa.ForeignKeyConstraint(['product_id'], ['products.id'], name=op.f('fk_product_photos_product_id_products'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('product_id', 'photo_id', name=op.f('pk_product_photos'))
    )
    op.create_index(op.f('ix_product_photos_photo_id'), 'product_photos', ['photo_id'], unique=False)
    op.add_column('trade_points', sa.Column('avatar_photo_id', sa.Uuid(), nullable=True))
    op.create_index(op.f('ix_trade_points_avatar_photo_id'), 'trade_points', ['avatar_photo_id'], unique=False)
    op.create_foreign_key(op.f('fk_trade_points_avatar_photo_id_photos'), 'trade_points', 'photos', ['avatar_photo_id'], ['id'])


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_constraint(op.f('fk_trade_points_avatar_photo_id_photos'), 'trade_points', type_='foreignkey')
    op.drop_index(op.f('ix_trade_points_avatar_photo_id'), table_name='trade_points')
    op.drop_column('trade_points', 'avatar_photo_id')
    op.drop_index(op.f('ix_product_photos_photo_id'), table_name='product_photos')
    op.drop_table('product_photos')
    op.drop_index(op.f('ix_trade_point_photos_photo_id'), table_name='trade_point_photos')
    op.drop_table('trade_point_photos')
    op.drop_index(op.f('ix_photos_uploaded_by'), table_name='photos')
    op.drop_index(op.f('ix_photos_unused_since'), table_name='photos')
    op.drop_table('photos')
