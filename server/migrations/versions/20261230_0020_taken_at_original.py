"""Keep the extracted capture date next to a date the user corrected (OP-042).

Revision ID: 0020
Revises: 0019
Create Date: 2026-12-30

``assets.taken_at_original`` (JSONB: ``local``, ``tzOffsetMin``, ``utc``, ``source``,
``confidence``) holds what the metadata stage resolved while ``taken_at_source`` is ``user``.
"Revert to original date" restores it. Null for every asset that was never edited. No trigger
changes: the date columns already bump ``rev`` and feed the change log.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0020"
down_revision: str | None = "0019"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("assets", sa.Column("taken_at_original", postgresql.JSONB(astext_type=sa.Text())))


def downgrade() -> None:
    op.drop_column("assets", "taken_at_original")
