"""Deep-zoom tile pyramids of large photos (OP-039).

Revision ID: 0018
Revises: 0017
Create Date: 2026-12-29

* ``stored_objects.role`` accepts ``tiles``: one encrypted object per photo holding every tile of
  its pyramid (OPHE role byte 0x09), under ``d/`` like the other derivatives.
* ``asset_tiles``: one row per tiled photo, with the geometry, the picture the tiles were made
  from and the pack index (where each tile starts in the pack). Deleting the pack's
  ``stored_objects`` row or the asset deletes the row.

No data is written: the ``tiles-backfill`` job queues the ``tiles`` stage for existing large
photos a batch at a time. The downgrade deletes the tile rows; the packs stay in the bucket as
unreferenced objects for the orphan sweep.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0018"
down_revision: str | None = "0017"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

OLD = (
    "role IN ('original', 'thumb256', 'preview2048', 'video720', 'poster', 'facecrop', "
    "'thumb_s', 'thumb_m')"
)
NEW = (
    "role IN ('original', 'thumb256', 'preview2048', 'video720', 'poster', 'facecrop', "
    "'thumb_s', 'thumb_m', 'tiles')"
)


def upgrade() -> None:
    op.drop_constraint(op.f("ck_stored_objects_role"), "stored_objects", type_="check")
    op.create_check_constraint(op.f("ck_stored_objects_role"), "stored_objects", NEW)
    op.create_table(
        "asset_tiles",
        sa.Column("asset_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("library_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("object_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("width", sa.Integer(), nullable=False),
        sa.Column("height", sa.Integer(), nullable=False),
        sa.Column("tile_size", sa.SmallInteger(), nullable=False),
        sa.Column("overlap", sa.SmallInteger(), nullable=False),
        sa.Column("format", sa.Text(), nullable=False),
        sa.Column("source", sa.Text(), nullable=False),
        sa.Column("offsets", sa.LargeBinary(), nullable=False),
        sa.Column("version", sa.Text(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("format IN ('webp', 'jpeg')", name=op.f("ck_asset_tiles_format")),
        sa.CheckConstraint(
            "source IN ('image', 'embedded', 'demosaic')", name=op.f("ck_asset_tiles_source")
        ),
        sa.CheckConstraint("width > 0 AND height > 0", name=op.f("ck_asset_tiles_size_positive")),
        sa.CheckConstraint("tile_size > 0 AND overlap >= 0", name=op.f("ck_asset_tiles_tiling")),
        sa.ForeignKeyConstraint(
            ["asset_id"],
            ["assets.id"],
            name=op.f("fk_asset_tiles_asset_id_assets"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["library_id"],
            ["libraries.id"],
            name=op.f("fk_asset_tiles_library_id_libraries"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["object_id"],
            ["stored_objects.id"],
            name=op.f("fk_asset_tiles_object_id_stored_objects"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("asset_id", name=op.f("pk_asset_tiles")),
        sa.UniqueConstraint("object_id", name=op.f("uq_asset_tiles_object_id")),
    )
    op.create_index(op.f("ix_asset_tiles_library_id"), "asset_tiles", ["library_id"], unique=False)


def downgrade() -> None:
    op.drop_index(op.f("ix_asset_tiles_library_id"), table_name="asset_tiles")
    op.drop_table("asset_tiles")
    op.execute("DELETE FROM stored_objects WHERE role = 'tiles'")
    op.drop_constraint(op.f("ck_stored_objects_role"), "stored_objects", type_="check")
    op.create_check_constraint(op.f("ck_stored_objects_role"), "stored_objects", OLD)
