"""Parts of one size in the bucket (encryption design 7.1).

Revision ID: 0025
Revises: 0024
Create Date: 2027-01-05

Cloudflare R2 assembles a multipart upload only if all its parts but the last have the same size.
Uploads were cut so that the first was 108 bytes longer, and files of three or more parts could not
be finished there.

``uploads.bucket_layout`` says how a session is cut. The sessions that exist keep 1, the old cut:
their parts are in the bucket already. ``upload_parts.carry`` holds the end of a part's ciphertext
(at most 108 bytes) that the next bucket part starts with, so that any process can send that one.

Both columns change the catalog only (one is nullable, the other has a constant default); no row is
rewritten. The lock timeout is there for the reason given in 0024. Downgrading loses the layout:
sessions that are open then fail and are sent again. Finished uploads are not affected.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0025"
down_revision: str | None = "0024"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '15s'")
    op.add_column(
        "uploads",
        sa.Column("bucket_layout", sa.SmallInteger(), server_default=sa.text("1"), nullable=False),
    )
    op.add_column("upload_parts", sa.Column("carry", sa.LargeBinary()))
    op.execute("SET LOCAL lock_timeout TO DEFAULT")


def downgrade() -> None:
    op.drop_column("upload_parts", "carry")
    op.drop_column("uploads", "bucket_layout")
