"""Suggested tags: what the user has said about them.

Revision ID: 0033
Revises: 0032
Create Date: 2027-01-13

docs/design/search-and-people.md, section 11. New tables only; no existing row is read or changed.
The suggestions themselves are stored nowhere. Downgrading forgets the answers; tags stay.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0033"
down_revision: str | None = "0032"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

UUID = postgresql.UUID(as_uuid=True)


def _fk(table: str, column: str, to: str, ondelete: str = "CASCADE") -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint(
        [column], [f"{to}.id"], name=op.f(f"fk_{table}_{column}_{to}"), ondelete=ondelete
    )


def upgrade() -> None:
    op.create_table(
        "suggested_words",
        sa.Column("library_id", UUID, nullable=False),
        sa.Column("word", sa.Text(), nullable=False),
        sa.Column("off", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("tag_id", UUID, nullable=True),
        _fk("suggested_words", "library_id", "libraries"),
        _fk("suggested_words", "tag_id", "tags", "SET NULL"),
        sa.PrimaryKeyConstraint("library_id", "word", name=op.f("pk_suggested_words")),
    )
    op.create_index(op.f("ix_suggested_words_tag_id"), "suggested_words", ["tag_id"])

    op.create_table(
        "tag_refusals",
        sa.Column("asset_id", UUID, nullable=False),
        sa.Column("word", sa.Text(), nullable=False),
        sa.Column("library_id", UUID, nullable=False),
        _fk("tag_refusals", "asset_id", "assets"),
        _fk("tag_refusals", "library_id", "libraries"),
        sa.PrimaryKeyConstraint("asset_id", "word", name=op.f("pk_tag_refusals")),
    )
    op.create_index(op.f("ix_tag_refusals_library_id"), "tag_refusals", ["library_id"])


def downgrade() -> None:
    op.drop_table("tag_refusals")
    op.drop_table("suggested_words")
