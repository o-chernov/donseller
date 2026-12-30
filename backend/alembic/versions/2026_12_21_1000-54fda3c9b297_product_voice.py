"""Закрытые записи для временных заданий и учёт этапа распознавания."""

import sqlalchemy as sa

from alembic import op

revision = "54fda3c9b297"
down_revision = "d3c92af5018b"
branch_labels = None
depends_on = None

JOBS = "product_assistance_jobs"
FLAGS = ("with_voice", "transcription_started", "transcription_completed")


def upgrade() -> None:
    for name in FLAGS:
        op.add_column(JOBS, sa.Column(name, sa.Boolean(), nullable=False, server_default=sa.false()))
    op.create_table(
        "product_assistance_job_recordings",
        sa.Column("job_id", sa.Uuid(), sa.ForeignKey(JOBS + ".id", ondelete="CASCADE"), primary_key=True),
        sa.Column("content", sa.LargeBinary(), nullable=False),
        sa.Column("duration_ms", sa.Integer(), nullable=False),
        sa.CheckConstraint("duration_ms BETWEEN 1 AND 30000", name="duration"),
        sa.CheckConstraint("octet_length(content) BETWEEN 46 AND 960044", name="size"),
    )


def downgrade() -> None:
    # Старый воркер продолжит задания с фото. Только у незавершённых голосовых
    # снимаем резервы, сохраняем начатые обращения и ключ защиты от повторов.
    op.execute("""
        UPDATE product_assistance_project_usage p SET
            fills_reserved = fills_reserved - v.n,
            descriptions_reserved = descriptions_reserved - v.n,
            transcriptions_reserved = transcriptions_reserved - v.n,
            descriptions_used = descriptions_used + v.descriptions,
            transcriptions_used = transcriptions_used + v.transcriptions
        FROM (
            SELECT u.period_start, count(*) AS n,
                count(*) FILTER (WHERE j.description_started) AS descriptions,
                count(*) FILTER (WHERE j.transcription_started) AS transcriptions
            FROM product_assistance_project_usage u JOIN product_assistance_jobs j
              ON j.created_at >= u.period_start AND j.created_at < u.period_start + interval '24 hours'
            WHERE j.with_voice AND j.state IN ('pending', 'running')
            GROUP BY u.period_start
        ) v WHERE p.period_start = v.period_start
    """)
    op.execute("""
        UPDATE product_assistance_seller_usage u SET reserved = reserved - (
            SELECT count(*) FROM product_assistance_jobs j
            WHERE j.seller_id = u.seller_id AND j.with_voice AND j.state IN ('pending', 'running')
              AND j.created_at >= u.period_start AND j.created_at < u.period_start + interval '24 hours'
        ) WHERE reserved > 0
    """)
    op.execute("""
        UPDATE product_assistance_jobs
        SET state = 'failed', error_code = 'PRODUCT_BY_PHOTO_UNAVAILABLE',
            expires_at = now() + interval '30 minutes'
        WHERE with_voice AND state IN ('pending', 'running')
    """)
    op.drop_table("product_assistance_job_recordings")
    for name in reversed(FLAGS):
        op.drop_column(JOBS, name)
