"""Manual order inside an album (OP-041).

Revision ID: 0022
Revises: 0021
Create Date: 2026-12-31

``album_assets.position`` is the place of an item in its album's manual order. It is null until
somebody moves something: items without one sort after those with one, in the order they were added
(``openphotos.library.order``). A numeric, so there is always room between two positions and a move
writes only the rows it moves.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0022"
down_revision: str | None = "0021"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("album_assets", sa.Column("position", sa.Numeric(), nullable=True))


def downgrade() -> None:
    op.drop_column("album_assets", "position")
