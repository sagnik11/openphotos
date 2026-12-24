"""Smart search and people: vectors, faces, persons and the progress of the indexing.

Revision ID: 0028
Revises: 0027
Create Date: 2027-01-08

docs/design/search-and-people.md, section 4. Vectors are sealed (docs/design/encryption.md, section
2.6) in plain ``bytea`` columns: no extension is needed.

New tables only. Adding a foreign key locks the table it points to against writes for the moment
that takes; no existing row is read or changed. Downgrading forgets what was indexed, the names of
people and the corrections, not the photos (the face pictures become orphans in the bucket).
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0028"
down_revision: str | None = "0027"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

UUID = postgresql.UUID(as_uuid=True)


def _time(name: str) -> sa.Column[object]:
    return sa.Column(
        name, sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
    )


def _fk(table: str, column: str, to: str, ondelete: str = "CASCADE") -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint(
        [column], [f"{to}.id"], name=op.f(f"fk_{table}_{column}_{to}"), ondelete=ondelete
    )


def upgrade() -> None:
    op.create_table(
        "asset_vectors",
        sa.Column("asset_id", UUID, nullable=False),
        sa.Column("part", sa.SmallInteger(), server_default=sa.text("0"), nullable=False),
        sa.Column("library_id", UUID, nullable=False),
        sa.Column("model", sa.Text(), nullable=False),
        sa.Column("vector_enc", sa.LargeBinary(), nullable=False),
        sa.Column("seq", sa.BigInteger(), sa.Identity(), nullable=False),
        sa.CheckConstraint("part BETWEEN 0 AND 2", name=op.f("ck_asset_vectors_part")),
        _fk("asset_vectors", "asset_id", "assets"),
        _fk("asset_vectors", "library_id", "libraries"),
        sa.PrimaryKeyConstraint("asset_id", "part", name=op.f("pk_asset_vectors")),
    )
    op.create_index("ix_asset_vectors_library_id_seq", "asset_vectors", ["library_id", "seq"])

    op.create_table(
        "people",
        sa.Column("id", UUID, nullable=False),
        sa.Column("library_id", UUID, nullable=False),
        sa.Column("name", sa.Text(), nullable=True),
        sa.Column("hidden", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("cover_face_id", UUID, nullable=True),
        _time("created_at"),
        _time("updated_at"),
        sa.CheckConstraint("length(name) BETWEEN 1 AND 200", name=op.f("ck_people_name_length")),
        _fk("people", "library_id", "libraries"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_people")),
    )
    op.create_index(op.f("ix_people_library_id"), "people", ["library_id"])
    op.create_index(
        "uq_people_library_id_name",
        "people",
        ["library_id", sa.text("lower(name)")],
        unique=True,
        postgresql_where=sa.text("name IS NOT NULL"),
    )

    op.create_table(
        "faces",
        sa.Column("id", UUID, nullable=False),
        sa.Column("library_id", UUID, nullable=False),
        sa.Column("asset_id", UUID, nullable=False),
        sa.Column("person_id", UUID, nullable=True),
        sa.Column("assigned_by", sa.Text(), nullable=True),
        sa.Column("box", postgresql.ARRAY(sa.REAL()), nullable=False),
        sa.Column("frame", sa.SmallInteger(), server_default=sa.text("0"), nullable=False),
        sa.Column("score", sa.REAL(), nullable=False),
        sa.Column("quality", sa.REAL(), nullable=False),
        sa.Column("crop_object_id", UUID, nullable=True),
        sa.Column("forgotten_at", sa.DateTime(timezone=True), nullable=True),
        _time("created_at"),
        sa.CheckConstraint("assigned_by IN ('auto', 'user')", name=op.f("ck_faces_assigned_by")),
        sa.CheckConstraint(
            "cardinality(box) = 4 AND 0 <= ALL (box) AND 1 >= ALL (box)", name=op.f("ck_faces_box")
        ),
        sa.CheckConstraint("frame BETWEEN 0 AND 2", name=op.f("ck_faces_frame")),
        _fk("faces", "asset_id", "assets"),
        _fk("faces", "crop_object_id", "stored_objects", "SET NULL"),
        _fk("faces", "library_id", "libraries"),
        _fk("faces", "person_id", "people", "SET NULL"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_faces")),
    )
    op.create_index(op.f("ix_faces_asset_id"), "faces", ["asset_id"])
    op.create_index(op.f("ix_faces_crop_object_id"), "faces", ["crop_object_id"])
    op.create_index(op.f("ix_faces_person_id"), "faces", ["person_id"])
    op.create_index("ix_faces_library_id_person_id", "faces", ["library_id", "person_id"])
    # The two tables point at each other. ``people`` is still empty here.
    op.create_foreign_key(
        op.f("fk_people_cover_face_id_faces"),
        "people",
        "faces",
        ["cover_face_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_index(op.f("ix_people_cover_face_id"), "people", ["cover_face_id"])

    op.create_table(
        "face_vectors",
        sa.Column("face_id", UUID, nullable=False),
        sa.Column("library_id", UUID, nullable=False),
        sa.Column("model", sa.Text(), nullable=False),
        sa.Column("vector_enc", sa.LargeBinary(), nullable=False),
        sa.Column("seq", sa.BigInteger(), sa.Identity(), nullable=False),
        _fk("face_vectors", "face_id", "faces"),
        _fk("face_vectors", "library_id", "libraries"),
        sa.PrimaryKeyConstraint("face_id", name=op.f("pk_face_vectors")),
    )
    op.create_index("ix_face_vectors_library_id_seq", "face_vectors", ["library_id", "seq"])

    op.create_table(
        "face_not_person",
        sa.Column("face_id", UUID, nullable=False),
        sa.Column("person_id", UUID, nullable=False),
        sa.Column("library_id", UUID, nullable=False),
        _fk("face_not_person", "face_id", "faces"),
        _fk("face_not_person", "library_id", "libraries"),
        _fk("face_not_person", "person_id", "people"),
        sa.PrimaryKeyConstraint("face_id", "person_id", name=op.f("pk_face_not_person")),
    )
    op.create_index(op.f("ix_face_not_person_library_id"), "face_not_person", ["library_id"])
    op.create_index(op.f("ix_face_not_person_person_id"), "face_not_person", ["person_id"])

    op.create_table(
        "ml_progress",
        sa.Column("feature", sa.Text(), nullable=False),
        sa.Column("state", sa.Text(), nullable=False),
        sa.Column("items_timed", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("seconds", sa.Double(), server_default=sa.text("0"), nullable=False),
        sa.Column("cpu_seconds", sa.Double(), server_default=sa.text("0"), nullable=False),
        sa.Column("cost_usd", sa.Double(), nullable=True),
        sa.Column("allowance_usd", sa.Double(), server_default=sa.text("1"), nullable=False),
        sa.Column("last_error", sa.Text(), nullable=True),
        _time("updated_at"),
        sa.CheckConstraint("feature IN ('search', 'people')", name=op.f("ck_ml_progress_feature")),
        sa.CheckConstraint(
            "state IN ('preparing', 'indexing', 'idle', 'needs_ok', 'failed')",
            name=op.f("ck_ml_progress_state"),
        ),
        sa.PrimaryKeyConstraint("feature", name=op.f("pk_ml_progress")),
    )


def downgrade() -> None:
    op.drop_table("ml_progress")
    op.drop_table("face_not_person")
    op.drop_table("face_vectors")
    op.drop_constraint(op.f("fk_people_cover_face_id_faces"), "people", type_="foreignkey")
    op.drop_table("faces")
    op.drop_table("people")
    op.drop_table("asset_vectors")
