"""Bucket connection wizard: storage_config prefix, provider options and the last check report.

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-21

OP-016 adds four columns to ``storage_config``:

* ``key_prefix``: where in the bucket OpenPhotos keeps its objects (``""`` or ``"a/b/"``).
* ``options``: non-secret provider options and display hints as JSON (``checksum_mode``,
  ``credentials_kind``, ``credentials_hint``). No credentials ever go in here.
* ``last_check_report``: the last connection check as JSON, shown in Settings and kept for the
  daily re-check to compare with.
* ``updated_at``.

Downgrade refuses to run if a row uses a key prefix, because dropping the column would silently
point the instance at the wrong objects.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0006"
down_revision: str | None = "0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "storage_config", sa.Column("key_prefix", sa.Text(), nullable=False, server_default="")
    )
    op.add_column(
        "storage_config",
        sa.Column(
            "options",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
    )
    op.add_column(
        "storage_config",
        sa.Column("last_check_report", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    )
    op.add_column(
        "storage_config",
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
    )


def downgrade() -> None:
    bind = op.get_bind()
    if bind.execute(sa.text("SELECT 1 FROM storage_config WHERE key_prefix <> ''")).first():
        raise RuntimeError(
            "refusing to downgrade: storage_config uses a key prefix that the old schema cannot "
            "represent"
        )
    for column in ("updated_at", "last_check_report", "options", "key_prefix"):
        op.drop_column("storage_config", column)
