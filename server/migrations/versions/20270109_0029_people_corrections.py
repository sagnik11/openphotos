"""People: "not the same person", and what a merge moved, for its undo.

Revision ID: 0029
Revises: 0028
Create Date: 2027-01-09

docs/design/search-and-people.md, section 4. New tables only; no existing row is read or changed.
Downgrading forgets the answers "not the same person", and the merges of the last minute cannot be
undone any more.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0029"
down_revision: str | None = "0028"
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
        "people_apart",
        sa.Column("person_a", UUID, nullable=False),
        sa.Column("person_b", UUID, nullable=False),
        sa.Column("library_id", UUID, nullable=False),
        sa.CheckConstraint("person_a < person_b", name=op.f("ck_people_apart_order")),
        _fk("people_apart", "library_id", "libraries"),
        _fk("people_apart", "person_a", "people"),
        _fk("people_apart", "person_b", "people"),
        sa.PrimaryKeyConstraint("person_a", "person_b", name=op.f("pk_people_apart")),
    )
    op.create_index(op.f("ix_people_apart_library_id"), "people_apart", ["library_id"])
    op.create_index(op.f("ix_people_apart_person_b"), "people_apart", ["person_b"])

    op.create_table(
        "people_merges",
        sa.Column("id", UUID, nullable=False),
        sa.Column("library_id", UUID, nullable=False),
        sa.Column("target_id", UUID, nullable=False),
        sa.Column("before", postgresql.JSONB(), nullable=False),
        _time("created_at"),
        _fk("people_merges", "library_id", "libraries"),
        _fk("people_merges", "target_id", "people"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_people_merges")),
    )
    op.create_index(op.f("ix_people_merges_library_id"), "people_merges", ["library_id"])
    op.create_index(op.f("ix_people_merges_target_id"), "people_merges", ["target_id"])


def downgrade() -> None:
    op.drop_table("people_merges")
    op.drop_table("people_apart")
