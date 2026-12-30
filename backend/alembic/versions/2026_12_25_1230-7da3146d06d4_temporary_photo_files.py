"""Временные копии снимка. Существующие фото остаются в файловом хранилище."""

import sqlalchemy as sa

from alembic import op

revision = "7da3146d06d4"
down_revision = "2c78f6af18c9"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("photos", sa.Column("file_source", sa.String()))
    op.create_table(
        "temporary_photo_files",
        sa.Column("photo_id", sa.Uuid(), sa.ForeignKey("photos.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("size", sa.String(), primary_key=True),
        sa.Column("content", sa.LargeBinary(), nullable=False),
    )


def downgrade() -> None:
    # Не потерять единственную копию и не пропустить параллельную загрузку
    # между проверкой и удалением таблицы. Порядок как при записи снимка.
    op.execute("LOCK TABLE photos, temporary_photo_files IN ACCESS EXCLUSIVE MODE")
    if op.get_bind().scalar(sa.text(
        "SELECT EXISTS (SELECT FROM photos WHERE file_source = 'temporary') "
        "OR EXISTS (SELECT FROM temporary_photo_files)"
    )):
        raise RuntimeError("Перед откатом нужно сохранить временные фотографии")
    op.drop_table("temporary_photo_files")
    op.drop_column("photos", "file_source")
