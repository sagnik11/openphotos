"""Resumable upload sessions: crypto state on ``uploads`` and the write-ahead ``upload_parts``.

Revision ID: 0008
Revises: 0007
Create Date: 2026-12-22

OP-023, the ``uploads`` row of docs/design/encryption.md section 8 and the write-ahead part hash of
section 7.1:

* ``uploads`` gains the object it writes (``object_id``, ``object_key``), its OPHE header
  (``crypto_header``, 108 bytes: the data key is stored only wrapped inside it, under library key
  ``library_key_version``), the fixed chunk grid (``part_size``, ``part_count``), the media type
  (``mime``, ``kind``, ``is_raw``), the client's and the server's SHA-256, capture hints, the
  outcome (``asset_id``, ``outcome``, ``failure``) and cleanup bookkeeping. The state list adds
  ``verifying`` and ``failed``.
* ``upload_parts`` replaces the ``part_hashes jsonb`` the design sketched with a table: one row per
  part, inserted first-writer-wins and committed before the part is encrypted. A table gives that
  insert a primary key to conflict on, so two processes can never both record a part.
* ``gcs_remainder`` from the design is not added: the GCS adapter (OP-015) assembles parts with
  compose, which accepts parts of any size, so no ciphertext has to be carried between parts.

Nothing created ``uploads`` rows before this revision, so the upgrade refuses to run if any exist
rather than invent crypto state for them. Downgrade drops in-progress sessions' crypto state: their
multipart uploads can then only be removed by the bucket's lifecycle rule (server/README.md).
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import context, op
from sqlalchemy.dialects import postgresql

revision: str = "0008"
down_revision: str | None = "0007"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

UUID = postgresql.UUID(as_uuid=True)
NOW = sa.text("now()")

OLD_STATES = "'created', 'uploading', 'completing', 'complete', 'aborted', 'expired'"
NEW_STATES = (
    "'created', 'uploading', 'completing', 'verifying', 'complete', 'aborted', 'expired', 'failed'"
)

CHECKS = {
    "kind": "kind IN ('photo', 'video')",
    "outcome": "outcome IN ('created', 'duplicate')",
    "bytes_range": "bytes >= 0 AND received_bytes <= bytes",
    "crypto_header_len": "length(crypto_header) = 108",
    "part_size_chunks": "part_size > 0 AND mod(part_size, 65536) = 0",
    "part_count_range": "part_count BETWEEN 1 AND 10000",
    "declared_sha256_hex": "declared_sha256 ~ '^[0-9a-f]{64}$'",
    "sha256_hex": "sha256 ~ '^[0-9a-f]{64}$'",
    "outcome_when_complete": "(state = 'complete') = (outcome IS NOT NULL)",
}

NEW_COLUMNS = (
    "mime",
    "kind",
    "is_raw",
    "object_id",
    "object_key",
    "crypto_header",
    "library_key_version",
    "part_size",
    "part_count",
    "declared_sha256",
    "sha256",
    "capture_hints",
    "asset_id",
    "outcome",
    "failure",
    "updated_at",
    "completed_at",
    "cleaned_at",
)


def upgrade() -> None:
    if not context.is_offline_mode() and (
        op.get_bind().execute(sa.text("SELECT EXISTS (SELECT 1 FROM uploads)")).scalar()
    ):
        raise RuntimeError(
            "uploads has rows, but nothing created upload sessions before revision 0007; "
            "they have no crypto state and cannot be migrated."
        )
    op.drop_constraint(op.f("ck_uploads_state"), "uploads", type_="check")
    op.create_check_constraint(op.f("ck_uploads_state"), "uploads", f"state IN ({NEW_STATES})")

    op.add_column("uploads", sa.Column("mime", sa.Text(), nullable=False))
    op.add_column("uploads", sa.Column("kind", sa.Text(), nullable=False))
    op.add_column(
        "uploads",
        sa.Column("is_raw", sa.Boolean(), server_default=sa.text("false"), nullable=False),
    )
    op.add_column("uploads", sa.Column("object_id", UUID, nullable=False))
    op.add_column("uploads", sa.Column("object_key", sa.Text(), nullable=False))
    op.add_column("uploads", sa.Column("crypto_header", sa.LargeBinary(), nullable=False))
    op.add_column("uploads", sa.Column("library_key_version", sa.Integer(), nullable=False))
    op.add_column("uploads", sa.Column("part_size", sa.Integer(), nullable=False))
    op.add_column("uploads", sa.Column("part_count", sa.Integer(), nullable=False))
    op.add_column("uploads", sa.Column("declared_sha256", sa.String(64), nullable=True))
    op.add_column("uploads", sa.Column("sha256", sa.String(64), nullable=True))
    op.add_column(
        "uploads",
        sa.Column(
            "capture_hints",
            postgresql.JSONB(),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
    )
    op.add_column("uploads", sa.Column("asset_id", UUID, nullable=True))
    op.add_column("uploads", sa.Column("outcome", sa.Text(), nullable=True))
    op.add_column("uploads", sa.Column("failure", sa.Text(), nullable=True))
    op.add_column(
        "uploads",
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=NOW, nullable=False),
    )
    op.add_column("uploads", sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("uploads", sa.Column("cleaned_at", sa.DateTime(timezone=True), nullable=True))

    for name, condition in CHECKS.items():
        op.create_check_constraint(op.f(f"ck_uploads_{name}"), "uploads", condition)
    op.create_unique_constraint(op.f("uq_uploads_object_id"), "uploads", ["object_id"])
    op.create_unique_constraint(op.f("uq_uploads_object_key"), "uploads", ["object_key"])
    op.create_foreign_key(
        op.f("fk_uploads_asset_id_assets"),
        "uploads",
        "assets",
        ["asset_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_index("ix_uploads_user_id_state", "uploads", ["user_id", "state"])
    op.create_index("ix_uploads_state_expires_at", "uploads", ["state", "expires_at"])
    op.create_index(
        "ix_uploads_library_id_cleanup",
        "uploads",
        ["library_id"],
        postgresql_where=sa.text(
            "cleaned_at IS NULL AND state IN ('aborted', 'expired', 'failed')"
        ),
    )

    op.create_table(
        "upload_parts",
        sa.Column("upload_id", UUID, nullable=False),
        sa.Column("part_number", sa.Integer(), nullable=False),
        sa.Column("library_id", UUID, nullable=False),
        sa.Column("sha256", sa.LargeBinary(), nullable=False),
        sa.Column("plaintext_bytes", sa.Integer(), nullable=False),
        sa.Column("etag", sa.Text(), nullable=True),
        sa.Column("ciphertext_bytes", sa.Integer(), nullable=True),
        sa.Column("hashed_at", sa.DateTime(timezone=True), server_default=NOW, nullable=False),
        sa.Column("stored_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "part_number BETWEEN 1 AND 10000", name=op.f("ck_upload_parts_part_number_range")
        ),
        sa.CheckConstraint("length(sha256) = 32", name=op.f("ck_upload_parts_sha256_len")),
        sa.CheckConstraint(
            "plaintext_bytes >= 0", name=op.f("ck_upload_parts_plaintext_bytes_nonneg")
        ),
        sa.ForeignKeyConstraint(
            ["upload_id"],
            ["uploads.id"],
            name=op.f("fk_upload_parts_upload_id_uploads"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["library_id"],
            ["libraries.id"],
            name=op.f("fk_upload_parts_library_id_libraries"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("upload_id", "part_number", name=op.f("pk_upload_parts")),
    )
    op.create_index(op.f("ix_upload_parts_library_id"), "upload_parts", ["library_id"])


def downgrade() -> None:
    op.drop_index(op.f("ix_upload_parts_library_id"), table_name="upload_parts")
    op.drop_table("upload_parts")
    op.drop_index("ix_uploads_library_id_cleanup", table_name="uploads")
    op.drop_index("ix_uploads_state_expires_at", table_name="uploads")
    op.drop_index("ix_uploads_user_id_state", table_name="uploads")
    op.drop_constraint(op.f("fk_uploads_asset_id_assets"), "uploads", type_="foreignkey")
    op.drop_constraint(op.f("uq_uploads_object_key"), "uploads", type_="unique")
    op.drop_constraint(op.f("uq_uploads_object_id"), "uploads", type_="unique")
    for name in CHECKS:
        op.drop_constraint(op.f(f"ck_uploads_{name}"), "uploads", type_="check")
    # Sessions without crypto state cannot be resumed by the old schema's code (there is none).
    op.execute("DELETE FROM uploads")
    for column in reversed(NEW_COLUMNS):
        op.drop_column("uploads", column)
    op.drop_constraint(op.f("ck_uploads_state"), "uploads", type_="check")
    op.create_check_constraint(op.f("ck_uploads_state"), "uploads", f"state IN ({OLD_STATES})")
