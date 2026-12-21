"""Metadata extraction (OP-025): date confidence, wider date sources, extracted fields.

Revision ID: 0007
Revises: 0006
Create Date: 2026-12-21

* ``assets.taken_at_confidence`` (``high``/``medium``/``low``), next to ``taken_at_source``.
* ``assets.taken_at_source`` gains the values of the full resolution chain: ``exif-other``,
  ``xmp``, ``iptc``, ``gps``, ``filename`` and ``upload-time``.
* ``asset_metadata`` gets typed columns for the fields filters and the info panel read.

Downgrade maps the new sources back to ``file-mtime`` (the closest old value: "not from the
camera") before narrowing the check constraint, and drops the new columns.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0007"
down_revision: str | None = "0006"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

OLD_SOURCES = ("exif", "exif-no-tz", "video-meta", "file-mtime", "user")
NEW_SOURCES = (
    "exif",
    "exif-no-tz",
    "exif-other",
    "xmp",
    "iptc",
    "video-meta",
    "gps",
    "filename",
    "file-mtime",
    "upload-time",
    "user",
)
METADATA_COLUMNS: tuple[tuple[str, sa.types.TypeEngine], ...] = (
    ("lens", sa.Text()),
    ("software", sa.Text()),
    ("exposure_time_s", sa.Float()),
    ("f_number", sa.Float()),
    ("iso", sa.Integer()),
    ("focal_length_mm", sa.Float()),
    ("focal_length_35mm", sa.Float()),
    ("gps_direction", sa.Float()),
    ("width", sa.Integer()),
    ("height", sa.Integer()),
)


def _in(column: str, values: Sequence[str]) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


def upgrade() -> None:
    op.drop_constraint(op.f("ck_assets_taken_at_source"), "assets", type_="check")
    op.create_check_constraint(
        op.f("ck_assets_taken_at_source"), "assets", _in("taken_at_source", NEW_SOURCES)
    )
    op.add_column("assets", sa.Column("taken_at_confidence", sa.Text(), nullable=True))
    op.create_check_constraint(
        op.f("ck_assets_taken_at_confidence"),
        "assets",
        _in("taken_at_confidence", ("high", "medium", "low")),
    )
    for name, kind in METADATA_COLUMNS:
        op.add_column("asset_metadata", sa.Column(name, kind, nullable=True))


def downgrade() -> None:
    for name, _kind in reversed(METADATA_COLUMNS):
        op.drop_column("asset_metadata", name)
    op.drop_constraint(op.f("ck_assets_taken_at_confidence"), "assets", type_="check")
    op.drop_column("assets", "taken_at_confidence")
    added = ", ".join(repr(v) for v in NEW_SOURCES if v not in OLD_SOURCES)
    # Constants from this module, no user input.
    sql = f"UPDATE assets SET taken_at_source = 'file-mtime' WHERE taken_at_source IN ({added})"  # noqa: S608
    op.execute(sql)
    op.drop_constraint(op.f("ck_assets_taken_at_source"), "assets", type_="check")
    op.create_check_constraint(
        op.f("ck_assets_taken_at_source"), "assets", _in("taken_at_source", OLD_SOURCES)
    )
