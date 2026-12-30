"""Подключение, независимые настройки паузы и состояние внешних исполнителей."""

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import ARRAY

from alembic import op

revision = "2c78f6af18c9"
down_revision = "fe25a0611bd4"
branch_labels = None
depends_on = None

SETTINGS = "product_assistance_settings"
JOBS = "product_assistance_jobs"
HEALTH = "product_assistance_health"


def upgrade() -> None:
    for table in (SETTINGS, JOBS):
        op.add_column(table, sa.Column("provider", sa.String()))
        op.execute(f"UPDATE {table} SET provider='deepseek' WHERE model='primary'")
    op.add_column(SETTINGS, sa.Column("fallback_model", sa.String()))
    for field in ("failure_threshold", "failure_window_seconds", "pause_seconds"):
        op.add_column(SETTINGS, sa.Column(field, sa.Integer()))
    op.execute(
        f"UPDATE {SETTINGS} SET failure_threshold=2, failure_window_seconds=60, pause_seconds=60"
    )
    op.add_column(JOBS, sa.Column("profile_version", sa.Integer()))
    op.add_column(JOBS, sa.Column("speech_route", sa.String()))
    op.execute(
        f"UPDATE {JOBS} SET profile_version=1, "
        "speech_route=CASE WHEN with_voice THEN 'deepseek_asr' ELSE 'none' END WHERE model='primary'"
    )
    op.create_table(
        HEALTH,
        sa.Column("scope", sa.String(), primary_key=True),
        sa.Column("failures", ARRAY(sa.DateTime(timezone=True)), nullable=False),
        sa.Column("reason", sa.String()),
        sa.Column("retry_at", sa.DateTime(timezone=True)),
        sa.Column("probe_job_id", sa.Uuid()),
        sa.Column("probe_until", sa.DateTime(timezone=True)),
    )


def downgrade() -> None:
    # Старый воркер понимает лишь primary. Не менять адресата в очереди при откате.
    connection = op.get_bind()
    if connection.scalar(sa.text(
        f"SELECT EXISTS (SELECT 1 FROM {JOBS} WHERE model <> 'primary')"
    )):
        raise RuntimeError("Перед откатом дождитесь штатной уборки заданий нового подключения")
    op.execute(f"UPDATE {SETTINGS} SET enabled=false, model='primary', version=version+1 WHERE model <> 'primary'")
    op.drop_table(HEALTH)
    for field in ("provider", "profile_version", "speech_route"):
        op.drop_column(JOBS, field)
    for field in ("provider", "fallback_model", "failure_threshold", "failure_window_seconds", "pause_seconds"):
        op.drop_column(SETTINGS, field)
