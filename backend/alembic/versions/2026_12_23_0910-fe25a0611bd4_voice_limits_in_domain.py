"""Пределы WAV проверяет домен. Старые задания могут не содержать признаков речи."""

import sqlalchemy as sa

from alembic import op

revision = "fe25a0611bd4"
down_revision = "54fda3c9b297"
branch_labels = None
depends_on = None

JOBS = "product_assistance_jobs"
RECORDINGS = "product_assistance_job_recordings"
FLAGS = ("with_voice", "transcription_started", "transcription_completed")


def upgrade() -> None:
    for name in ("duration", "size"):
        op.drop_constraint(op.f(f"ck_{RECORDINGS}_{name}"), RECORDINGS, type_="check")
    for name in FLAGS:
        op.alter_column(JOBS, name, nullable=True, server_default=None)


def downgrade() -> None:
    # Задание, созданное старой версией без флагов, не использовало речь.
    for name in FLAGS:
        op.execute(f"UPDATE {JOBS} SET {name} = false WHERE {name} IS NULL")
        op.alter_column(JOBS, name, nullable=False, server_default=sa.false())
    op.create_check_constraint(
        op.f(f"ck_{RECORDINGS}_duration"), RECORDINGS, "duration_ms BETWEEN 1 AND 30000"
    )
    op.create_check_constraint(
        op.f(f"ck_{RECORDINGS}_size"), RECORDINGS, "octet_length(content) BETWEEN 46 AND 960044"
    )
