"""Второе мнение о поданной редакции товара. При установке выключено."""

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

from alembic import op

revision = "8c943e52d1af"
down_revision = "e6421a0b7e95"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "product_opinion_settings",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("model", sa.String(), nullable=False),
        sa.Column("daily_limit", sa.Integer(), nullable=False),
        sa.CheckConstraint("id = 1", name="singleton"),
    )
    op.execute(
        "INSERT INTO product_opinion_settings (id, version, enabled, model, daily_limit) "
        "VALUES (1, 1, false, 'yandex_flash', 0)"
    )
    op.create_table(
        "product_opinions",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("product_id", sa.Uuid(), nullable=False),
        sa.Column("submitted_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("photo_order", sa.LargeBinary(), nullable=False),
        sa.Column("rules_version", sa.Integer(), nullable=False),
        sa.Column("settings_version", sa.Integer(), nullable=False),
        sa.Column("model", sa.String(), nullable=False),
        sa.Column("profile_version", sa.Integer(), nullable=False),
        sa.Column("state", sa.String(), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True)),
        sa.Column("recommendation", sa.String()),
        sa.Column("signals", JSONB()),
        sa.UniqueConstraint("product_id", "submitted_at", "rules_version"),
    )
    op.create_index("ix_product_opinions_started_at", "product_opinions", ["started_at"])
    op.create_index("ix_product_opinions_expires_at", "product_opinions", ["expires_at"])


def downgrade() -> None:
    op.execute("LOCK TABLE product_opinion_settings, product_opinions IN ACCESS EXCLUSIVE MODE")
    if op.get_bind().scalar(sa.text("SELECT EXISTS (SELECT FROM product_opinions)")):
        raise RuntimeError("Нельзя потерять задания и расход второго мнения")
    op.drop_table("product_opinions")
    op.drop_table("product_opinion_settings")
