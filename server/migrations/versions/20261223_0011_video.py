"""Video probe facts and proxy status (OP-028): ``asset_videos``.

Revision ID: 0011
Revises: 0010
Create Date: 2026-12-23

One row per video, written by the ``video`` stage: container, profile, pixel format, audio codec,
frame rate (and whether it varies), whole-file bitrate, rotation, HDR flag, and the proxy outcome
(``proxy_status``: pending, ready, direct, off, skipped, failed, with ``proxy_reason``). Media
delivery reads ``proxy_status`` to decide whether the ``video`` variant is the proxy, the
original or absent. Duration, dimensions (after rotation), video codec and audio presence go
to the existing ``assets`` columns. No data is rewritten: videos uploaded earlier get a row when
their ``video`` job runs.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0011"
down_revision: str | None = "0010"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "asset_videos",
        sa.Column("asset_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("library_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("container", sa.Text(), nullable=True),
        sa.Column("video_profile", sa.Text(), nullable=True),
        sa.Column("pix_fmt", sa.Text(), nullable=True),
        sa.Column("audio_codec", sa.Text(), nullable=True),
        sa.Column("fps", sa.Float(), nullable=True),
        sa.Column("fps_variable", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("bitrate_bps", sa.BigInteger(), nullable=True),
        sa.Column("rotation", sa.SmallInteger(), server_default=sa.text("0"), nullable=False),
        sa.Column("hdr", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("proxy_status", sa.Text(), nullable=False),
        sa.Column("proxy_reason", sa.Text(), nullable=True),
        sa.Column(
            "probed_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint(
            "proxy_status IN ('pending', 'ready', 'direct', 'off', 'skipped', 'failed')",
            name=op.f("ck_asset_videos_proxy_status"),
        ),
        sa.ForeignKeyConstraint(
            ["asset_id"],
            ["assets.id"],
            name=op.f("fk_asset_videos_asset_id_assets"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["library_id"],
            ["libraries.id"],
            name=op.f("fk_asset_videos_library_id_libraries"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("asset_id", name=op.f("pk_asset_videos")),
    )
    op.create_index(op.f("ix_asset_videos_library_id"), "asset_videos", ["library_id"])


def downgrade() -> None:
    op.drop_index(op.f("ix_asset_videos_library_id"), table_name="asset_videos")
    op.drop_table("asset_videos")
