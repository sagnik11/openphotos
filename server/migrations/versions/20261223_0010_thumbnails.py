"""Thumbnails and previews (OP-026): placeholder and derivative status on ``assets``.

Revision ID: 0010
Revises: 0009
Create Date: 2026-12-23

* ``assets.thumbhash``: the ThumbHash placeholder (about 25 bytes).
* ``assets.preview_status`` (``ready``, ``failed``, ``unsupported``; null until the ``thumb`` stage
  has run) and ``assets.preview_error`` (why it failed or is unsupported), so the UI can say
  "Couldn't make a preview" instead of showing a spinner forever.

``phash`` and ``dominant_color`` already exist from schema v1; the stage now fills them.
No data is rewritten: assets already uploaded get their values when the ``thumb`` job runs.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0010"
down_revision: str | None = "0009"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

CHECK = "preview_status IN ('ready', 'failed', 'unsupported')"


def upgrade() -> None:
    op.add_column("assets", sa.Column("thumbhash", sa.LargeBinary(), nullable=True))
    op.add_column("assets", sa.Column("preview_status", sa.Text(), nullable=True))
    op.add_column("assets", sa.Column("preview_error", sa.Text(), nullable=True))
    op.create_check_constraint(op.f("ck_assets_preview_status"), "assets", CHECK)


def downgrade() -> None:
    op.drop_constraint(op.f("ck_assets_preview_status"), "assets", type_="check")
    op.drop_column("assets", "preview_error")
    op.drop_column("assets", "preview_status")
    op.drop_column("assets", "thumbhash")
