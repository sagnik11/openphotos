"""Trash purge and the storage meter (OP-031).

Revision ID: 0015
Revises: 0014
Create Date: 2026-12-26

``assets.purge_requested_at`` marks an asset that was deleted from the trash (or expired out of
it). It is the work list of the ``trash-purge`` job and the flag that makes the asset unreadable
at once; the job deletes the bucket objects first and the rows last, so a crash part way leaves
the mark in place and the retry finishes.

Three indexes: ``ix_assets_trash`` serves the keyset-paged trash listing,
``ix_assets_purge_pending`` the purge job's scan, and ``ix_stored_objects_usage``
(``library_id, role`` including ``bytes``) lets the storage meter sum ciphertext bytes by class
with an index-only scan.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0015"
down_revision: str | None = "0014"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("assets", sa.Column("purge_requested_at", sa.DateTime(timezone=True)))
    op.create_index(
        "ix_assets_trash",
        "assets",
        ["library_id", sa.text("trashed_at DESC"), sa.text("id DESC")],
        postgresql_where=sa.text("trashed_at IS NOT NULL AND purge_requested_at IS NULL"),
    )
    op.create_index(
        "ix_assets_purge_pending",
        "assets",
        ["library_id", "purge_requested_at"],
        postgresql_where=sa.text("purge_requested_at IS NOT NULL"),
    )
    op.create_index(
        "ix_stored_objects_usage",
        "stored_objects",
        ["library_id", "role"],
        postgresql_include=["bytes"],
    )


def downgrade() -> None:
    op.drop_index("ix_stored_objects_usage", table_name="stored_objects")
    op.drop_index("ix_assets_purge_pending", table_name="assets")
    op.drop_index("ix_assets_trash", table_name="assets")
    op.drop_column("assets", "purge_requested_at")
