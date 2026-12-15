"""Публичная витрина. Старые точки с пустым предпочтением получают обложку автоматически."""

import sqlalchemy as sa

from alembic import op

revision = "a81432dc9f71"
down_revision = "8cb1367e0d7a"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("trade_points", sa.Column("cover_enabled", sa.Boolean(), nullable=True))
    op.create_table(
        "storefront_banners",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "trade_point_id",
            sa.Uuid(),
            sa.ForeignKey("trade_points.id", ondelete="CASCADE"),
            unique=True,
            nullable=False,
        ),
        sa.Column("title", sa.String(), nullable=False),
        sa.Column("photo_id", sa.Uuid(), sa.ForeignKey("photos.id"), nullable=False),
        sa.Column("starts_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ends_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("is_enabled", sa.Boolean(), nullable=False),
        sa.Column("product_id", sa.Uuid(), sa.ForeignKey("products.id", ondelete="SET NULL")),
        sa.Column("category_id", sa.Uuid(), sa.ForeignKey("product_categories.id")),
        sa.Column("moderation_status", sa.String(), nullable=False),
        sa.Column("moderation_requested_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_storefront_banners_photo_id", "storefront_banners", ["photo_id"])
    op.create_index("ix_storefront_banners_product_id", "storefront_banners", ["product_id"])
    op.create_table(
        "trade_point_phones",
        sa.Column(
            "trade_point_id",
            sa.Uuid(),
            sa.ForeignKey("trade_points.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("phone", sa.String(), nullable=False),
        sa.Column("revision", sa.Uuid(), nullable=False),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("requested_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("reviewed_by", sa.Uuid(), sa.ForeignKey("users.id", ondelete="SET NULL")),
        sa.Column("reviewed_at", sa.DateTime(timezone=True)),
        sa.Column("rejection_reason", sa.String()),
    )
    op.create_table(
        "phone_reveal_counts",
        sa.Column(
            "trade_point_id",
            sa.Uuid(),
            sa.ForeignKey("trade_points.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("month", sa.DateTime(timezone=True), primary_key=True),
        sa.Column("source", sa.String(), primary_key=True),
        sa.Column("count", sa.Integer(), nullable=False),
    )
    op.create_table(
        "used_phone_reveal_actions",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index(
        "ix_used_phone_reveal_actions_expires_at", "used_phone_reveal_actions", ["expires_at"]
    )


def downgrade() -> None:
    op.drop_table("used_phone_reveal_actions")
    op.drop_table("phone_reveal_counts")
    op.drop_table("trade_point_phones")
    op.drop_table("storefront_banners")
    op.drop_column("trade_points", "cover_enabled")
