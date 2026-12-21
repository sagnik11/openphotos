"""RAW support (OP-027): which pixels a preview came from.

Revision ID: 0012
Revises: 0011
Create Date: 2026-12-24

``assets.preview_source``: ``image`` (an ordinary decoder), ``embedded`` (the JPEG a RAW file
carries) or ``demosaic`` (LibRaw developed the sensor data); null until the ``thumb`` stage has run
under this version. RAW+JPEG pairing needs no schema change: ``assets.paired_with`` exists since
schema v1. No data is rewritten: the handler version changed, so ``rerun_stale(stage="thumb")``
re-queues the photos made under the old one.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0012"
down_revision: str | None = "0011"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

CHECK = "preview_source IN ('image', 'embedded', 'demosaic')"


def upgrade() -> None:
    op.add_column("assets", sa.Column("preview_source", sa.Text(), nullable=True))
    op.create_check_constraint(op.f("ck_assets_preview_source"), "assets", CHECK)


def downgrade() -> None:
    op.drop_constraint(op.f("ck_assets_preview_source"), "assets", type_="check")
    op.drop_column("assets", "preview_source")
