"""Очередь публикации и изъятие фотографий."""

import sqlalchemy as sa

from alembic import op

revision = "3a4b8d71b064"
down_revision = "7da3146d06d4"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("photos", sa.Column("withdrawn_at", sa.DateTime(timezone=True)))
    op.add_column("photos", sa.Column("withdrawn_by", sa.Uuid(), sa.ForeignKey("users.id", ondelete="SET NULL")))
    op.create_table(
        "photo_publications",
        sa.Column("photo_id", sa.Uuid(), sa.ForeignKey("photos.id"), primary_key=True),
        sa.Column("attempt_id", sa.Uuid()),
        sa.Column("next_attempt_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("failures", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_photo_publications_next_attempt_at", "photo_publications", ["next_attempt_at"])
    # Между выпусками уже могли одобрить временные снимки. Воркер заново
    # проверит журнал, владельца и каждую связь. Сама миграция файлы не переносит.
    op.execute("""
        INSERT INTO photo_publications (photo_id, next_attempt_at, failures, created_at)
        SELECT id, now(), 0, now() FROM photos WHERE file_source='temporary' AND id IN (
            SELECT l.photo_id FROM product_photos l JOIN products p ON p.id=l.product_id
              WHERE p.moderation_status='approved'
            UNION ALL SELECT l.photo_id FROM trade_point_photos l JOIN trade_points t ON t.id=l.trade_point_id
              WHERE t.moderation_status='approved'
            UNION ALL SELECT avatar_photo_id FROM trade_points WHERE moderation_status='approved'
            UNION ALL SELECT photo_id FROM storefront_banners WHERE moderation_status='approved'
        )
    """)


def downgrade() -> None:
    op.execute("LOCK TABLE photos, photo_publications IN ACCESS EXCLUSIVE MODE")
    if op.get_bind().scalar(sa.text("SELECT EXISTS (SELECT FROM photos WHERE file_source='published')")):
        raise RuntimeError("Прежняя версия не знает путь опубликованных фото")
    if op.get_bind().scalar(sa.text(
        "SELECT EXISTS (SELECT FROM photo_publications) OR "
        "EXISTS (SELECT FROM photos WHERE withdrawn_at IS NOT NULL OR file_source='deleting')"
    )):
        raise RuntimeError("Нельзя потерять задания публикации или сведения об изъятии фото")
    op.drop_table("photo_publications")
    op.drop_column("photos", "withdrawn_by")
    op.drop_column("photos", "withdrawn_at")
