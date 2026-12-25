"""Tags: a user's own words for their photos.

Revision ID: 0030
Revises: 0029
Create Date: 2027-01-10

server/README.md, "Tags". New tables only; no existing row is read or changed. Downgrading forgets
the tags.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0030"
down_revision: str | None = "0029"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

UUID = postgresql.UUID(as_uuid=True)


def _time(name: str) -> sa.Column[object]:
    return sa.Column(
        name, sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
    )


def _fk(table: str, column: str, to: str) -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint(
        [column], [f"{to}.id"], name=op.f(f"fk_{table}_{column}_{to}"), ondelete="CASCADE"
    )


def upgrade() -> None:
    op.create_table(
        "tags",
        sa.Column("id", UUID, nullable=False),
        sa.Column("library_id", UUID, nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        _time("created_at"),
        sa.CheckConstraint("length(name) BETWEEN 1 AND 200", name=op.f("ck_tags_name_length")),
        _fk("tags", "library_id", "libraries"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_tags")),
    )
    op.create_index(
        "uq_tags_library_id_name", "tags", ["library_id", sa.text("lower(name)")], unique=True
    )

    op.create_table(
        "asset_tags",
        sa.Column("asset_id", UUID, nullable=False),
        sa.Column("tag_id", UUID, nullable=False),
        sa.Column("library_id", UUID, nullable=False),
        _time("added_at"),
        _fk("asset_tags", "asset_id", "assets"),
        _fk("asset_tags", "library_id", "libraries"),
        _fk("asset_tags", "tag_id", "tags"),
        sa.PrimaryKeyConstraint("asset_id", "tag_id", name=op.f("pk_asset_tags")),
    )
    op.create_index(op.f("ix_asset_tags_library_id"), "asset_tags", ["library_id"])
    op.create_index(op.f("ix_asset_tags_tag_id"), "asset_tags", ["tag_id"])


def downgrade() -> None:
    op.drop_table("asset_tags")
    op.drop_table("tags")
