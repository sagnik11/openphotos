"""Indexes for the shared filter model, the facet counts and the other sort orders (OP-036).

Revision ID: 0019
Revises: 0018
Create Date: 2026-12-29

All are partial (live assets only, like ``ix_assets_timeline``) and start with ``library_id``:

* ``ix_assets_uploaded``, ``ix_assets_name`` and ``ix_assets_size`` serve the keyset listing in
  the other orders (``sort=uploaded-*``, ``name-*``, ``size-*``); a backward scan serves the
  opposite direction.
* ``ix_assets_camera``, ``ix_assets_mime``, ``ix_assets_uploaded_by`` and ``ix_assets_gps``
  serve a selective facet (one camera, one type, one uploader, a map box) without reading the
  whole library.
* ``ix_assets_paired_with`` serves the RAW+JPEG partner lookups (an album that holds the RAW is
  an album of its JPEG) and the ``ON DELETE SET NULL`` of the pair link.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0019"
down_revision: str | None = "0018"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

INDEXES = (
    (
        "ix_assets_uploaded",
        "library_id, uploaded_at DESC, id DESC",
        "trashed_at IS NULL",
    ),
    ("ix_assets_name", "library_id, lower(file_name), id", "trashed_at IS NULL"),
    ("ix_assets_size", "library_id, bytes DESC, id DESC", "trashed_at IS NULL"),
    (
        "ix_assets_camera",
        "library_id, camera_id",
        "trashed_at IS NULL AND camera_id IS NOT NULL",
    ),
    ("ix_assets_mime", "library_id, mime", "trashed_at IS NULL"),
    (
        "ix_assets_uploaded_by",
        "library_id, uploaded_by",
        "trashed_at IS NULL AND uploaded_by IS NOT NULL",
    ),
    (
        "ix_assets_gps",
        "library_id, gps_lat, gps_lon",
        "trashed_at IS NULL AND gps_lat IS NOT NULL AND gps_lon IS NOT NULL",
    ),
    ("ix_assets_paired_with", "paired_with", "paired_with IS NOT NULL"),
)


def upgrade() -> None:
    for name, columns, where in INDEXES:
        op.execute(f"CREATE INDEX {name} ON assets ({columns}) WHERE {where}")


def downgrade() -> None:
    for name, _columns, _where in INDEXES:
        op.execute(f"DROP INDEX {name}")
