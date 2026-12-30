"""Условия заполнения карточки, тарифы и суточные счётчики. Запуск выключен."""

import sqlalchemy as sa

from alembic import op

revision = "2b9c9b443a72"
down_revision = "a81432dc9f71"
branch_labels = None
depends_on = None


def upgrade() -> None:
    settings = op.create_table(
        "product_assistance_settings",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("fills", sa.Integer(), nullable=False),
        sa.Column("descriptions", sa.Integer(), nullable=False),
        sa.Column("transcriptions", sa.Integer(), nullable=False),
        sa.Column("model", sa.String(), nullable=False),
        sa.Column("quality", sa.String(), nullable=False),
        sa.Column("style", sa.String(), nullable=False),
        sa.Column("target_length", sa.Integer(), nullable=False),
        sa.Column("additional_instruction", sa.String(500), nullable=False),
        sa.CheckConstraint("id = 1", name="singleton"),
    )
    policies = op.create_table(
        "product_assistance_policies",
        sa.Column("tariff", sa.String(), primary_key=True),
        sa.Column("settings_id", sa.Integer(), sa.ForeignKey("product_assistance_settings.id"), nullable=False),
        sa.Column("photo_allowed", sa.Boolean(), nullable=False),
        sa.Column("max_photos", sa.Integer(), nullable=False),
        sa.Column("voice_allowed", sa.Boolean(), nullable=False),
        sa.Column("max_photos_with_voice", sa.Integer(), nullable=False),
        sa.Column("daily_fill_limit", sa.Integer(), nullable=False),
    )
    op.create_table(
        "product_assistance_project_usage",
        sa.Column("period_start", sa.DateTime(timezone=True), primary_key=True),
        sa.Column("fills_used", sa.Integer(), nullable=False),
        sa.Column("fills_reserved", sa.Integer(), nullable=False),
        sa.Column("descriptions_used", sa.Integer(), nullable=False),
        sa.Column("descriptions_reserved", sa.Integer(), nullable=False),
        sa.Column("transcriptions_used", sa.Integer(), nullable=False),
        sa.Column("transcriptions_reserved", sa.Integer(), nullable=False),
    )
    op.create_table(
        "product_assistance_seller_usage",
        sa.Column("seller_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("period_start", sa.DateTime(timezone=True), primary_key=True),
        sa.Column("used", sa.Integer(), nullable=False),
        sa.Column("reserved", sa.Integer(), nullable=False),
    )
    # Квоты определим по результатам пробы. Возможности подготовлены для обоих тарифов.
    op.bulk_insert(settings, [
        {
            "id": 1, "version": 1, "enabled": False, "fills": 0, "descriptions": 0, "transcriptions": 0,
            "model": "primary", "quality": "standard", "style": "neutral", "target_length": 180,
            "additional_instruction": "",
        },
    ])
    op.bulk_insert(policies, [
        {
            "tariff": "free", "settings_id": 1, "photo_allowed": True, "max_photos": 1,
            "voice_allowed": False, "max_photos_with_voice": 1, "daily_fill_limit": 0,
        },
        {
            "tariff": "pro", "settings_id": 1, "photo_allowed": True, "max_photos": 5,
            "voice_allowed": True, "max_photos_with_voice": 2, "daily_fill_limit": 0,
        },
    ])


def downgrade() -> None:
    op.drop_table("product_assistance_seller_usage")
    op.drop_table("product_assistance_project_usage")
    op.drop_table("product_assistance_policies")
    op.drop_table("product_assistance_settings")
