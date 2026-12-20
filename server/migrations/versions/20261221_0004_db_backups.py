"""Encrypted database backups: the db_backups table.

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-21

Implements the ``db_backups`` row of docs/design/encryption.md section 8 (OP-019). The table is a
convenience index of ``backups/`` in the bucket: restore never depends on it. The key-lifecycle
settings (``instance.id``, ``crypto.*``, ``backup.last_success_at``) live in the existing
``settings`` table and need no schema change.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0004"
down_revision: str | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "db_backups",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("key", sa.Text(), nullable=False),
        sa.Column("bytes", sa.BigInteger(), nullable=False),
        sa.Column("plaintext_bytes", sa.BigInteger(), nullable=False),
        sa.Column("crypto_header", sa.LargeBinary(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("kind IN ('daily', 'weekly')", name=op.f("ck_db_backups_kind")),
        sa.CheckConstraint(
            "length(crypto_header) = 108", name=op.f("ck_db_backups_crypto_header_len")
        ),
        sa.CheckConstraint(
            "bytes >= 0 AND plaintext_bytes >= 0", name=op.f("ck_db_backups_sizes_nonneg")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_db_backups")),
        sa.UniqueConstraint("key", name=op.f("uq_db_backups_key")),
    )
    op.create_index(op.f("ix_db_backups_created_at"), "db_backups", ["created_at"])


def downgrade() -> None:
    # Dropping the index loses nothing: the backups themselves stay in the bucket.
    op.drop_index(op.f("ix_db_backups_created_at"), table_name="db_backups")
    op.drop_table("db_backups")
