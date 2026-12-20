"""Schema v1: instance tables, libraries, assets, stored objects, uploads and jobs.

Revision ID: 0001
Revises:
Create Date: 2026-12-20

The pgvector extension is intentionally not enabled here: no table in this revision has a
vector column. The migration that adds ``embeddings`` and ``faces`` will run
``CREATE EXTENSION IF NOT EXISTS vector``.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0001"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

UUID = postgresql.UUID(as_uuid=True)
NOW = sa.text("now()")


def _ts(name: str, *, nullable: bool = True, default_now: bool = False) -> sa.Column:
    return sa.Column(
        name,
        sa.DateTime(timezone=True),
        nullable=nullable,
        server_default=NOW if default_now else None,
    )


def _pk() -> sa.Column:
    return sa.Column("id", UUID, nullable=False)


def _library_id() -> sa.Column:
    return sa.Column("library_id", UUID, nullable=False)


def upgrade() -> None:
    op.create_table(
        "users",
        _pk(),
        sa.Column("email", sa.Text(), nullable=False),
        sa.Column("display_name", sa.Text(), nullable=False),
        sa.Column("role", sa.Text(), nullable=False),
        sa.Column("password_hash", sa.Text(), nullable=True),
        _ts("created_at", nullable=False, default_now=True),
        _ts("disabled_at"),
        sa.CheckConstraint("role IN ('owner', 'member')", name=op.f("ck_users_role")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_users")),
    )
    op.create_index("uq_users_email_lower", "users", [sa.text("lower(email)")], unique=True)

    op.create_table(
        "sessions",
        _pk(),
        sa.Column("user_id", UUID, nullable=False),
        sa.Column("token_hash", sa.LargeBinary(), nullable=False),
        sa.Column("device", sa.Text(), nullable=True),
        _ts("created_at", nullable=False, default_now=True),
        _ts("last_used_at", nullable=False, default_now=True),
        _ts("expires_at", nullable=False),
        _ts("revoked_at"),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("fk_sessions_user_id_users"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_sessions")),
        sa.UniqueConstraint("token_hash", name=op.f("uq_sessions_token_hash")),
    )
    op.create_index(op.f("ix_sessions_user_id"), "sessions", ["user_id"])

    op.create_table(
        "invites",
        _pk(),
        sa.Column("token_hash", sa.LargeBinary(), nullable=False),
        sa.Column("created_by", UUID, nullable=False),
        sa.Column("role", sa.Text(), nullable=False),
        _ts("created_at", nullable=False, default_now=True),
        _ts("expires_at", nullable=False),
        _ts("used_at"),
        sa.Column("used_by", UUID, nullable=True),
        sa.CheckConstraint("role IN ('owner', 'member')", name=op.f("ck_invites_role")),
        sa.ForeignKeyConstraint(
            ["created_by"],
            ["users.id"],
            name=op.f("fk_invites_created_by_users"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["used_by"], ["users.id"], name=op.f("fk_invites_used_by_users"), ondelete="SET NULL"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_invites")),
        sa.UniqueConstraint("token_hash", name=op.f("uq_invites_token_hash")),
    )

    op.create_table(
        "storage_config",
        _pk(),
        sa.Column("provider", sa.Text(), nullable=False),
        sa.Column("bucket", sa.Text(), nullable=False),
        sa.Column("region", sa.Text(), nullable=True),
        sa.Column("endpoint", sa.Text(), nullable=True),
        sa.Column("path_style", sa.Boolean(), nullable=False),
        sa.Column("credentials_enc", sa.LargeBinary(), nullable=True),
        _ts("last_check_at"),
        _ts("created_at", nullable=False, default_now=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_storage_config")),
    )

    op.create_table(
        "settings",
        sa.Column("key", sa.Text(), nullable=False),
        sa.Column("value", postgresql.JSONB(), nullable=False),
        sa.Column("updated_by", UUID, nullable=True),
        _ts("updated_at", nullable=False, default_now=True),
        sa.ForeignKeyConstraint(
            ["updated_by"],
            ["users.id"],
            name=op.f("fk_settings_updated_by_users"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("key", name=op.f("pk_settings")),
    )

    op.create_table(
        "audit_log",
        _pk(),
        _ts("at", nullable=False, default_now=True),
        sa.Column("actor_id", UUID, nullable=True),
        sa.Column("action", sa.Text(), nullable=False),
        sa.Column("target", sa.Text(), nullable=True),
        sa.Column("detail", postgresql.JSONB(), nullable=True),
        sa.ForeignKeyConstraint(
            ["actor_id"],
            ["users.id"],
            name=op.f("fk_audit_log_actor_id_users"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_audit_log")),
    )
    op.create_index(op.f("ix_audit_log_at"), "audit_log", ["at"])

    op.create_table(
        "libraries",
        _pk(),
        sa.Column("owner_id", UUID, nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("key_version", sa.Integer(), nullable=False),
        sa.Column("wrapped_key", sa.LargeBinary(), nullable=True),
        _ts("created_at", nullable=False, default_now=True),
        sa.ForeignKeyConstraint(
            ["owner_id"], ["users.id"], name=op.f("fk_libraries_owner_id_users"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_libraries")),
    )
    op.create_index(op.f("ix_libraries_owner_id"), "libraries", ["owner_id"])

    op.create_table(
        "cameras",
        _pk(),
        _library_id(),
        sa.Column("make", sa.Text(), nullable=False),
        sa.Column("model", sa.Text(), nullable=False),
        sa.Column("lens", sa.Text(), server_default="", nullable=False),
        sa.ForeignKeyConstraint(
            ["library_id"],
            ["libraries.id"],
            name=op.f("fk_cameras_library_id_libraries"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_cameras")),
        sa.UniqueConstraint(
            "library_id",
            "make",
            "model",
            "lens",
            name=op.f("uq_cameras_library_id_make_model_lens"),
        ),
    )
    op.create_index(op.f("ix_cameras_library_id"), "cameras", ["library_id"])

    op.create_table(
        "assets",
        _pk(),
        _library_id(),
        sa.Column("sha256", sa.String(length=64), nullable=False),
        sa.Column("file_name", sa.Text(), nullable=False),
        sa.Column("mime", sa.Text(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("is_raw", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("paired_with", UUID, nullable=True),
        sa.Column("bytes", sa.BigInteger(), nullable=False),
        sa.Column("width", sa.Integer(), nullable=True),
        sa.Column("height", sa.Integer(), nullable=True),
        sa.Column("duration_ms", sa.Integer(), nullable=True),
        sa.Column("video_codec", sa.Text(), nullable=True),
        sa.Column("has_audio", sa.Boolean(), nullable=True),
        sa.Column("orientation", sa.SmallInteger(), nullable=True),
        sa.Column("taken_at_local", sa.DateTime(timezone=False), nullable=True),
        sa.Column("tz_offset_min", sa.Integer(), nullable=True),
        _ts("taken_at_utc"),
        sa.Column("taken_at_source", sa.Text(), nullable=True),
        _ts("uploaded_at", nullable=False, default_now=True),
        sa.Column("uploaded_by", UUID, nullable=True),
        sa.Column("favorite", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        _ts("trashed_at"),
        sa.Column("gps_lat", sa.Float(), nullable=True),
        sa.Column("gps_lon", sa.Float(), nullable=True),
        sa.Column("gps_alt", sa.Float(), nullable=True),
        sa.Column("gps_source", sa.Text(), nullable=True),
        sa.Column("camera_id", UUID, nullable=True),
        sa.Column("caption", sa.Text(), nullable=True),
        sa.Column("phash", sa.BigInteger(), nullable=True),
        sa.Column("dominant_color", sa.LargeBinary(), nullable=True),
        sa.Column("rev", sa.Integer(), server_default=sa.text("1"), nullable=False),
        sa.CheckConstraint("kind IN ('photo', 'video')", name=op.f("ck_assets_kind")),
        sa.CheckConstraint(
            "taken_at_source IN ('exif', 'exif-no-tz', 'video-meta', 'file-mtime', 'user')",
            name=op.f("ck_assets_taken_at_source"),
        ),
        sa.CheckConstraint("orientation BETWEEN 1 AND 8", name=op.f("ck_assets_orientation")),
        sa.CheckConstraint("length(sha256) = 64", name=op.f("ck_assets_sha256_hex")),
        sa.ForeignKeyConstraint(
            ["library_id"],
            ["libraries.id"],
            name=op.f("fk_assets_library_id_libraries"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["paired_with"],
            ["assets.id"],
            name=op.f("fk_assets_paired_with_assets"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["uploaded_by"],
            ["users.id"],
            name=op.f("fk_assets_uploaded_by_users"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["camera_id"],
            ["cameras.id"],
            name=op.f("fk_assets_camera_id_cameras"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_assets")),
        sa.UniqueConstraint("library_id", "sha256", name=op.f("uq_assets_library_id_sha256")),
    )
    op.create_index(op.f("ix_assets_library_id"), "assets", ["library_id"])
    op.create_index(
        "ix_assets_library_id_taken_at_local",
        "assets",
        ["library_id", sa.text("taken_at_local DESC")],
    )
    op.create_index("ix_assets_library_id_trashed_at", "assets", ["library_id", "trashed_at"])

    op.create_table(
        "asset_metadata",
        sa.Column("asset_id", UUID, nullable=False),
        _library_id(),
        sa.Column("raw", postgresql.JSONB(), nullable=False),
        sa.Column("parser_version", sa.Text(), nullable=False),
        sa.ForeignKeyConstraint(
            ["asset_id"],
            ["assets.id"],
            name=op.f("fk_asset_metadata_asset_id_assets"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["library_id"],
            ["libraries.id"],
            name=op.f("fk_asset_metadata_library_id_libraries"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("asset_id", name=op.f("pk_asset_metadata")),
    )
    op.create_index(op.f("ix_asset_metadata_library_id"), "asset_metadata", ["library_id"])

    op.create_table(
        "stored_objects",
        _pk(),
        _library_id(),
        sa.Column("asset_id", UUID, nullable=True),
        sa.Column("role", sa.Text(), nullable=False),
        sa.Column("key", sa.Text(), nullable=False),
        sa.Column("bytes", sa.BigInteger(), nullable=False),
        sa.Column("wrapped_data_key", sa.LargeBinary(), nullable=True),
        sa.Column("library_key_version", sa.Integer(), nullable=True),
        sa.Column("format_version", sa.Integer(), server_default=sa.text("1"), nullable=False),
        _ts("created_at", nullable=False, default_now=True),
        sa.CheckConstraint(
            "role IN ('original', 'thumb256', 'preview2048', 'video720', 'poster', 'facecrop')",
            name=op.f("ck_stored_objects_role"),
        ),
        sa.ForeignKeyConstraint(
            ["library_id"],
            ["libraries.id"],
            name=op.f("fk_stored_objects_library_id_libraries"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["asset_id"],
            ["assets.id"],
            name=op.f("fk_stored_objects_asset_id_assets"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_stored_objects")),
        sa.UniqueConstraint("key", name=op.f("uq_stored_objects_key")),
    )
    op.create_index(op.f("ix_stored_objects_library_id"), "stored_objects", ["library_id"])
    op.create_index("ix_stored_objects_asset_id_role", "stored_objects", ["asset_id", "role"])

    op.create_table(
        "uploads",
        _pk(),
        _library_id(),
        sa.Column("user_id", UUID, nullable=False),
        sa.Column("file_name", sa.Text(), nullable=False),
        sa.Column("bytes", sa.BigInteger(), nullable=False),
        sa.Column("received_bytes", sa.BigInteger(), server_default=sa.text("0"), nullable=False),
        _ts("client_modified_at"),
        sa.Column("multipart_id", sa.Text(), nullable=True),
        sa.Column("state", sa.Text(), nullable=False),
        _ts("created_at", nullable=False, default_now=True),
        _ts("expires_at", nullable=False),
        sa.CheckConstraint(
            "state IN ('created', 'uploading', 'completing', 'complete', 'aborted', 'expired')",
            name=op.f("ck_uploads_state"),
        ),
        sa.CheckConstraint("received_bytes >= 0", name=op.f("ck_uploads_received_bytes_nonneg")),
        sa.ForeignKeyConstraint(
            ["library_id"],
            ["libraries.id"],
            name=op.f("fk_uploads_library_id_libraries"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("fk_uploads_user_id_users"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_uploads")),
    )
    op.create_index(op.f("ix_uploads_library_id"), "uploads", ["library_id"])

    op.create_table(
        "jobs",
        _pk(),
        _library_id(),
        sa.Column("asset_id", UUID, nullable=True),
        sa.Column("stage", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), server_default="queued", nullable=False),
        sa.Column("priority", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("model_version", sa.Text(), nullable=True),
        sa.Column("attempts", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("error", sa.Text(), nullable=True),
        _ts("run_after", nullable=False, default_now=True),
        sa.Column("locked_by", sa.Text(), nullable=True),
        _ts("lease_expires_at"),
        _ts("created_at", nullable=False, default_now=True),
        _ts("updated_at", nullable=False, default_now=True),
        sa.CheckConstraint(
            "stage IN ('store', 'metadata', 'thumb', 'video', 'place', 'event', 'embed', 'tag', "
            "'face-detect', 'face-embed', 'face-assign', 'graph')",
            name=op.f("ck_jobs_stage"),
        ),
        sa.CheckConstraint(
            "status IN ('queued', 'running', 'succeeded', 'failed')",
            name=op.f("ck_jobs_status"),
        ),
        sa.ForeignKeyConstraint(
            ["library_id"],
            ["libraries.id"],
            name=op.f("fk_jobs_library_id_libraries"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["asset_id"], ["assets.id"], name=op.f("fk_jobs_asset_id_assets"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_jobs")),
    )
    op.create_index(op.f("ix_jobs_library_id"), "jobs", ["library_id"])
    op.create_index(
        "uq_jobs_asset_id_stage",
        "jobs",
        ["asset_id", "stage"],
        unique=True,
        postgresql_where=sa.text("asset_id IS NOT NULL"),
    )
    op.create_index("ix_jobs_claim", "jobs", ["status", "priority", "run_after"])


def downgrade() -> None:
    for table in (
        "jobs",
        "uploads",
        "stored_objects",
        "asset_metadata",
        "assets",
        "cameras",
        "libraries",
        "audit_log",
        "settings",
        "storage_config",
        "invites",
        "sessions",
        "users",
    ):
        op.drop_table(table)
