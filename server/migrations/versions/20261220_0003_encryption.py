"""Encryption at rest: library_keys, system_keys and the OPHE columns of stored_objects.

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-20

Implements the OP-018 rows of docs/design/encryption.md section 8:

* ``libraries.wrapped_key`` moves to a new ``library_keys`` table (several versions, and two
  wraps per version during a master-key rotation); ``system_keys`` holds the backup key.
* ``stored_objects.wrapped_data_key`` is replaced by ``crypto_header`` (the full 108-byte OPHE
  header) and ``plaintext_bytes`` is added; ``library_key_version`` becomes NOT NULL and gets an
  index with ``library_id`` for the re-key job; ``bytes`` is documented as the ciphertext length.

The ``uploads`` columns and ``db_backups`` from the same section belong to OP-023 and OP-019.

No data is converted: before this revision nothing was ever encrypted, so the old columns can
only be empty. Upgrade and downgrade refuse to run, rather than drop key material, if they are not.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import context, op
from sqlalchemy.dialects import postgresql

revision: str = "0003"
down_revision: str | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

UUID = postgresql.UUID(as_uuid=True)
NOW = sa.text("now()")
BYTES_COMMENT = "Ciphertext length in the bucket, for storage accounting"


def _refuse_if(sql: str, message: str) -> None:
    if context.is_offline_mode():
        return
    if op.get_bind().execute(sa.text(f"SELECT EXISTS ({sql})")).scalar():
        raise RuntimeError(message)


def _key_table(name: str, *leading: sa.Column, fk: sa.ForeignKeyConstraint | None = None) -> None:
    pk = [c.name for c in leading] + ["version", "master_key_id"]
    constraints: list[sa.Constraint] = [
        sa.CheckConstraint(
            "state IN ('active', 'retiring', 'retired')", name=op.f(f"ck_{name}_state")
        ),
        sa.CheckConstraint("version >= 1", name=op.f(f"ck_{name}_version_positive")),
        sa.CheckConstraint("length(master_key_id) = 8", name=op.f(f"ck_{name}_master_key_id_len")),
        sa.CheckConstraint(
            "wrapped_key IS NULL OR length(wrapped_key) = 69",
            name=op.f(f"ck_{name}_wrapped_key_len"),
        ),
        sa.CheckConstraint(
            "state = 'retired' OR wrapped_key IS NOT NULL",
            name=op.f(f"ck_{name}_wrapped_key_present"),
        ),
        sa.PrimaryKeyConstraint(*pk, name=op.f(f"pk_{name}")),
    ]
    if fk is not None:
        constraints.append(fk)
    op.create_table(
        name,
        *leading,
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("master_key_id", sa.LargeBinary(), nullable=False),
        sa.Column("wrapped_key", sa.LargeBinary(), nullable=True),
        sa.Column("state", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=NOW, nullable=False),
        sa.Column("retired_at", sa.DateTime(timezone=True), nullable=True),
        *constraints,
    )


def upgrade() -> None:
    _refuse_if(
        "SELECT 1 FROM stored_objects",
        "stored_objects has rows written before encryption existed; they cannot be migrated.",
    )
    _refuse_if(
        "SELECT 1 FROM libraries WHERE wrapped_key IS NOT NULL",
        "libraries.wrapped_key has values in an undefined format; refusing to drop them.",
    )

    _key_table(
        "library_keys",
        sa.Column("library_id", UUID, nullable=False),
        fk=sa.ForeignKeyConstraint(
            ["library_id"],
            ["libraries.id"],
            name=op.f("fk_library_keys_library_id_libraries"),
            ondelete="CASCADE",
        ),
    )
    _key_table("system_keys")
    op.drop_column("libraries", "wrapped_key")

    op.drop_column("stored_objects", "wrapped_data_key")
    op.add_column("stored_objects", sa.Column("crypto_header", sa.LargeBinary(), nullable=False))
    op.add_column("stored_objects", sa.Column("plaintext_bytes", sa.BigInteger(), nullable=False))
    op.alter_column(
        "stored_objects", "library_key_version", existing_type=sa.Integer(), nullable=False
    )
    op.alter_column(
        "stored_objects",
        "bytes",
        existing_type=sa.BigInteger(),
        existing_nullable=False,
        comment=BYTES_COMMENT,
    )
    op.create_check_constraint(
        op.f("ck_stored_objects_crypto_header_len"),
        "stored_objects",
        "format_version <> 1 OR length(crypto_header) = 108",
    )
    op.create_index(
        "ix_stored_objects_library_id_library_key_version",
        "stored_objects",
        ["library_id", "library_key_version"],
    )


def downgrade() -> None:
    message = "refusing to downgrade: it would drop wrapped keys or object headers ({})"
    _refuse_if("SELECT 1 FROM stored_objects", message.format("stored_objects"))
    _refuse_if("SELECT 1 FROM library_keys", message.format("library_keys"))
    _refuse_if("SELECT 1 FROM system_keys", message.format("system_keys"))

    op.drop_index("ix_stored_objects_library_id_library_key_version", table_name="stored_objects")
    op.drop_constraint(op.f("ck_stored_objects_crypto_header_len"), "stored_objects", type_="check")
    op.alter_column(
        "stored_objects",
        "bytes",
        existing_type=sa.BigInteger(),
        existing_nullable=False,
        comment=None,
        existing_comment=BYTES_COMMENT,
    )
    op.alter_column(
        "stored_objects", "library_key_version", existing_type=sa.Integer(), nullable=True
    )
    op.drop_column("stored_objects", "plaintext_bytes")
    op.drop_column("stored_objects", "crypto_header")
    op.add_column("stored_objects", sa.Column("wrapped_data_key", sa.LargeBinary(), nullable=True))

    op.add_column("libraries", sa.Column("wrapped_key", sa.LargeBinary(), nullable=True))
    op.drop_table("system_keys")
    op.drop_table("library_keys")
