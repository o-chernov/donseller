"""Временные задания помощника, защита от дублей и связи с фото."""

import sqlalchemy as sa

from alembic import op

revision = "d3c92af5018b"
down_revision = "2b9c9b443a72"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "product_assistance_jobs",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("seller_id", sa.Uuid(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("trade_point_id", sa.Uuid(), sa.ForeignKey("trade_points.id", ondelete="SET NULL")),
        sa.Column("request_key", sa.Uuid(), nullable=False),
        sa.Column("input_fingerprint", sa.LargeBinary(), nullable=False),
        sa.Column("state", sa.String(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("attempt_id", sa.Uuid()),
        sa.Column("description_started", sa.Boolean(), nullable=False),
        sa.Column("settings_version", sa.Integer(), nullable=False),
        sa.Column("model", sa.String(), nullable=False),
        sa.Column("quality", sa.String(), nullable=False),
        sa.Column("style", sa.String(), nullable=False),
        sa.Column("target_length", sa.Integer(), nullable=False),
        sa.Column("additional_instruction", sa.String(500), nullable=False),
        sa.Column("name", sa.String()),
        sa.Column("category_id", sa.Uuid()),
        sa.Column("description", sa.String()),
        sa.Column("error_code", sa.String()),
        sa.UniqueConstraint("seller_id", "request_key"),
    )
    op.create_index("ix_product_assistance_jobs_expires_at", "product_assistance_jobs", ["expires_at"])
    op.create_index(
        "ix_product_assistance_jobs_trade_point_id", "product_assistance_jobs", ["trade_point_id"]
    )
    op.create_table(
        "product_assistance_job_photos",
        sa.Column("job_id", sa.Uuid(), sa.ForeignKey("product_assistance_jobs.id", ondelete="CASCADE"),
                  primary_key=True),
        sa.Column("photo_id", sa.Uuid(), sa.ForeignKey("photos.id"), primary_key=True),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.UniqueConstraint("job_id", "position"),
    )
    op.create_index(
        "ix_product_assistance_job_photos_photo_id", "product_assistance_job_photos", ["photo_id"]
    )


def downgrade() -> None:
    # После отката некому завершить оставшиеся задания. Сохраняем расход
    # начатых описаний на исходные сутки, остальные резервы освобождаем.
    op.execute("""
        UPDATE product_assistance_project_usage AS usage
        SET fills_reserved = 0, descriptions_reserved = 0,
            descriptions_used = descriptions_used + (
                SELECT count(*) FROM product_assistance_jobs AS job
                WHERE job.state = 'running' AND job.description_started
                    AND job.created_at >= usage.period_start
                    AND job.created_at < usage.period_start + interval '24 hours'
            )
        WHERE fills_reserved > 0 OR descriptions_reserved > 0
    """)
    op.execute("UPDATE product_assistance_seller_usage SET reserved = 0 WHERE reserved > 0")
    op.drop_table("product_assistance_job_photos")
    op.drop_table("product_assistance_jobs")
