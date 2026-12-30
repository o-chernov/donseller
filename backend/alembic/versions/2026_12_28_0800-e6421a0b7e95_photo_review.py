"""Открытый вопрос по снимку и номер в выбранном наборе помощника."""

import sqlalchemy as sa

from alembic import op

revision = "e6421a0b7e95"
down_revision = "3a4b8d71b064"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("photos", sa.Column("review_requested_at", sa.DateTime(timezone=True)))
    op.create_index(
        "ix_photos_review_requested_at", "photos", ["review_requested_at"],
        postgresql_where=sa.text("review_requested_at IS NOT NULL"),
    )
    op.add_column("product_assistance_jobs", sa.Column("photo_index", sa.Integer()))


def downgrade() -> None:
    op.execute("LOCK TABLE photos, product_assistance_jobs IN ACCESS EXCLUSIVE MODE")
    if op.get_bind().scalar(sa.text("SELECT EXISTS (SELECT FROM photos WHERE review_requested_at IS NOT NULL)")):
        raise RuntimeError("Нельзя потерять открытые проверки фотографий")
    op.drop_column("product_assistance_jobs", "photo_index")
    op.drop_index("ix_photos_review_requested_at", table_name="photos")
    op.drop_column("photos", "review_requested_at")
