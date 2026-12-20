"""Job queue: dead-letter and cancelled states, payload, attempt budget, lease index.

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-21

OP-022. ``failed`` becomes ``dead`` (the dead-letter state) and ``cancelled`` is added. The
closed stage list is dropped in favour of a name-format check: handlers register stages in code,
so later pipeline issues add stages without a migration.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0005"
down_revision: str | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

OLD_STAGES = (
    "'store', 'metadata', 'thumb', 'video', 'place', 'event', 'embed', 'tag', "
    "'face-detect', 'face-embed', 'face-assign', 'graph'"
)


def upgrade() -> None:
    op.drop_constraint(op.f("ck_jobs_status"), "jobs", type_="check")
    op.drop_constraint(op.f("ck_jobs_stage"), "jobs", type_="check")
    op.execute("UPDATE jobs SET status = 'dead' WHERE status = 'failed'")
    op.create_check_constraint(
        op.f("ck_jobs_status"),
        "jobs",
        "status IN ('queued', 'running', 'succeeded', 'dead', 'cancelled')",
    )
    op.create_check_constraint(op.f("ck_jobs_stage_format"), "jobs", "stage ~ '^[a-z][a-z0-9-]*$'")
    op.add_column(
        "jobs",
        sa.Column(
            "payload",
            postgresql.JSONB(),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
    )
    op.add_column(
        "jobs",
        sa.Column("max_attempts", sa.Integer(), server_default=sa.text("4"), nullable=False),
    )
    op.create_index(
        "ix_jobs_lease",
        "jobs",
        ["lease_expires_at"],
        postgresql_where=sa.text("status = 'running'"),
    )


def downgrade() -> None:
    op.drop_index("ix_jobs_lease", table_name="jobs")
    op.drop_column("jobs", "max_attempts")
    op.drop_column("jobs", "payload")
    op.drop_constraint(op.f("ck_jobs_stage_format"), "jobs", type_="check")
    op.drop_constraint(op.f("ck_jobs_status"), "jobs", type_="check")
    op.execute(f"DELETE FROM jobs WHERE stage NOT IN ({OLD_STAGES})")  # noqa: S608
    op.execute("UPDATE jobs SET status = 'failed' WHERE status IN ('dead', 'cancelled')")
    op.create_check_constraint(
        op.f("ck_jobs_status"), "jobs", "status IN ('queued', 'running', 'succeeded', 'failed')"
    )
    op.create_check_constraint(op.f("ck_jobs_stage"), "jobs", f"stage IN ({OLD_STAGES})")
