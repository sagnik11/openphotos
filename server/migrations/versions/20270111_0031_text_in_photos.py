"""Text in photos: what was read, sealed.

Revision ID: 0031
Revises: 0030
Create Date: 2027-01-11

docs/design/search-and-people.md, section 4. One new table. ``ml_progress`` may have a row for the
new feature as well, which its check did not allow; no existing row is read or changed.
Downgrading deletes what was read. The photos can be read again.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0031"
down_revision: str | None = "0030"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

UUID = postgresql.UUID(as_uuid=True)
CHECK = "ck_ml_progress_feature"


def upgrade() -> None:
    op.create_table(
        "asset_texts",
        sa.Column("asset_id", UUID, nullable=False),
        sa.Column("library_id", UUID, nullable=False),
        sa.Column("model", sa.Text(), nullable=False),
        sa.Column("text_enc", sa.LargeBinary(), nullable=True),
        sa.Column("seq", sa.BigInteger(), sa.Identity(always=False), nullable=False),
        sa.ForeignKeyConstraint(
            ["asset_id"],
            ["assets.id"],
            name=op.f("fk_asset_texts_asset_id_assets"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["library_id"],
            ["libraries.id"],
            name=op.f("fk_asset_texts_library_id_libraries"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("asset_id", name=op.f("pk_asset_texts")),
    )
    op.create_index("ix_asset_texts_library_id_seq", "asset_texts", ["library_id", "seq"])
    op.drop_constraint(op.f(CHECK), "ml_progress", type_="check")
    op.create_check_constraint(
        op.f(CHECK), "ml_progress", "feature IN ('search', 'people', 'text')"
    )


def downgrade() -> None:
    op.execute("DELETE FROM ml_progress WHERE feature = 'text'")
    op.drop_constraint(op.f(CHECK), "ml_progress", type_="check")
    op.create_check_constraint(op.f(CHECK), "ml_progress", "feature IN ('search', 'people')")
    op.drop_table("asset_texts")
