"""Which look-alike photos the user has kept together (OP-066).

Revision ID: 0026
Revises: 0025
Create Date: 2027-01-06

One row per photo that was kept in a review at ``/duplicates``. Photos kept together share a
``review_id``; a group in which all have the same one is not shown again. Not a column of
``assets``: a review changes nothing about the photo, so it must not move its revision or the
change feed.

A new table; nothing else is touched. Downgrading forgets the reviews, and the groups are shown
again.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0026"
down_revision: str | None = "0025"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "similar_reviews",
        sa.Column("asset_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("library_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("review_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column(
            "reviewed_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["asset_id"],
            ["assets.id"],
            name=op.f("fk_similar_reviews_asset_id_assets"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["library_id"],
            ["libraries.id"],
            name=op.f("fk_similar_reviews_library_id_libraries"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("asset_id", name=op.f("pk_similar_reviews")),
    )
    op.create_index(op.f("ix_similar_reviews_library_id"), "similar_reviews", ["library_id"])


def downgrade() -> None:
    op.drop_table("similar_reviews")
