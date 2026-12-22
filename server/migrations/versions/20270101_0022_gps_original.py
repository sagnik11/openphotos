"""Keep the position the file says next to one the user set (OP-047).

Revision ID: 0022
Revises: 0021
Create Date: 2027-01-01

``asset_metadata.gps_original`` (JSONB: ``lat``, ``lon``, ``alt``) is the GPS position read from
the file, or null when it has none. "Reset to original" restores it. The metadata stage writes it;
for photos it read before this revision, the first edit copies the position from ``assets``.

It is not a column of ``assets`` on purpose: a change there is compared by the triggers that tell
the people of a shared album about a photo (0021), and they must not learn of a position.

Adding a nullable column without a default changes the catalog only, no row is rewritten. It still
needs the table for itself for a moment, and everyone who reads it queues behind that request, so it
gives up after 15 seconds instead of holding them up behind a long transaction (a backup). The
upgrade then fails without having changed anything and can be run again.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0022"
down_revision: str | None = "0021"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '15s'")
    op.add_column(
        "asset_metadata", sa.Column("gps_original", postgresql.JSONB(astext_type=sa.Text()))
    )
    op.execute("SET LOCAL lock_timeout TO DEFAULT")


def downgrade() -> None:
    op.drop_column("asset_metadata", "gps_original")
