"""The server library (OP-030): timeline order, albums, and the change log behind sync and SSE.

Revision ID: 0013
Revises: 0012
Create Date: 2026-12-25

``assets`` gains ``updated_at`` and ``taken_at_sort``, the timeline key: the capture time as read
(``taken_at_local``) or, until the metadata stage has run, the upload time as a UTC wall clock.
A ``BEFORE`` trigger keeps both current and increments ``rev`` when a user-editable field changes
(favorite, caption, dates, trash, file name, location), which is what ``If-Match`` compares.

``albums`` and ``album_assets`` replace the 0.1.0 ``Photo.album`` string (many-to-many).

``library_changes`` holds one row per asset or album that ever changed, with the library's
sequence number of its latest change and whether it is now live (``upsert``) or gone (``delete``,
which includes trashed assets). ``library_sequences`` holds each library's last number. Deferred
constraint triggers on ``assets``, ``asset_videos``, ``albums`` and ``album_assets`` write both at
commit time, so the counter row is locked only while a transaction commits: within a library the
numbers are dense and follow commit order, and a client that has seen ``n`` misses nothing by
asking for changes after ``n``. The same triggers ``NOTIFY openphotos_library`` with the change,
which the API turns into Server-Sent Events.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0013"
down_revision: str | None = "0012"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TOUCH_FUNCTION = """
CREATE FUNCTION op_assets_touch() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    NEW.taken_at_sort := COALESCE(NEW.taken_at_local, NEW.uploaded_at AT TIME ZONE 'UTC');
    IF TG_OP = 'UPDATE' THEN
        IF NEW IS DISTINCT FROM OLD THEN
            NEW.updated_at := now();
        END IF;
        IF NEW.rev = OLD.rev AND (
            NEW.favorite, NEW.caption, NEW.taken_at_local, NEW.tz_offset_min, NEW.taken_at_utc,
            NEW.trashed_at, NEW.file_name, NEW.gps_lat, NEW.gps_lon
        ) IS DISTINCT FROM (
            OLD.favorite, OLD.caption, OLD.taken_at_local, OLD.tz_offset_min, OLD.taken_at_utc,
            OLD.trashed_at, OLD.file_name, OLD.gps_lat, OLD.gps_lon
        ) THEN
            NEW.rev := OLD.rev + 1;
        END IF;
    END IF;
    RETURN NEW;
END
$$
"""

# Runs at commit (deferred), once per changed row. The outcome is read from the current state,
# not from the row images, so cascades and several changes in one transaction end up right.
CHANGE_FUNCTION = """
CREATE FUNCTION op_record_change() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    rec record;
    lib uuid;
    ent text;
    eid uuid;
    kind text;
    s bigint;
BEGIN
    IF TG_OP = 'DELETE' THEN
        rec := OLD;
    ELSE
        rec := NEW;
    END IF;
    lib := rec.library_id;
    IF TG_TABLE_NAME = 'assets' THEN
        ent := 'asset';
        eid := rec.id;
    ELSIF TG_TABLE_NAME = 'asset_videos' THEN
        ent := 'asset';
        eid := rec.asset_id;
    ELSIF TG_TABLE_NAME = 'albums' THEN
        ent := 'album';
        eid := rec.id;
    ELSE
        ent := 'album';
        eid := rec.album_id;
    END IF;
    -- The library itself may be going away (its owner was deleted): nothing to record.
    PERFORM 1 FROM libraries WHERE id = lib;
    IF NOT FOUND THEN
        RETURN NULL;
    END IF;
    IF ent = 'asset' THEN
        PERFORM 1 FROM assets WHERE id = eid AND trashed_at IS NULL;
    ELSE
        PERFORM 1 FROM albums WHERE id = eid;
    END IF;
    IF FOUND THEN
        kind := 'upsert';
    ELSE
        kind := 'delete';
    END IF;
    INSERT INTO library_sequences AS q (library_id, last_seq) VALUES (lib, 1)
        ON CONFLICT (library_id) DO UPDATE SET last_seq = q.last_seq + 1
        RETURNING q.last_seq INTO s;
    INSERT INTO library_changes (library_id, entity, entity_id, op, seq, changed_at)
        VALUES (lib, ent, eid, kind, s, now())
        ON CONFLICT (library_id, entity, entity_id)
        DO UPDATE SET op = EXCLUDED.op, seq = EXCLUDED.seq, changed_at = EXCLUDED.changed_at;
    PERFORM pg_notify(
        'openphotos_library',
        json_build_object('library', lib, 'seq', s, 'entity', ent, 'id', eid, 'op', kind)::text
    );
    RETURN NULL;
END
$$
"""

# (trigger name, table, events, when)
CHANGE_TRIGGERS = (
    ("op_changes_write", "assets", "INSERT OR DELETE", None),
    ("op_changes_update", "assets", "UPDATE", "OLD.* IS DISTINCT FROM NEW.*"),
    ("op_changes_write", "asset_videos", "INSERT OR DELETE", None),
    ("op_changes_update", "asset_videos", "UPDATE", "OLD.* IS DISTINCT FROM NEW.*"),
    ("op_changes_write", "albums", "INSERT OR DELETE", None),
    ("op_changes_update", "albums", "UPDATE", "OLD.* IS DISTINCT FROM NEW.*"),
    ("op_changes_write", "album_assets", "INSERT OR DELETE", None),
)


def upgrade() -> None:
    # --- assets: timeline key, updated_at, rev ---------------------------------------------
    op.add_column(
        "assets",
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
    )
    op.add_column("assets", sa.Column("taken_at_sort", sa.DateTime(timezone=False), nullable=True))
    op.execute(
        "UPDATE assets SET taken_at_sort = COALESCE(taken_at_local, uploaded_at AT TIME ZONE 'UTC')"
    )
    op.alter_column("assets", "taken_at_sort", nullable=False)
    op.execute(TOUCH_FUNCTION)
    op.execute(
        "CREATE TRIGGER op_assets_touch BEFORE INSERT OR UPDATE ON assets "
        "FOR EACH ROW EXECUTE FUNCTION op_assets_touch()"
    )
    op.create_index(
        "ix_assets_timeline",
        "assets",
        ["library_id", sa.text("taken_at_sort DESC"), sa.text("id DESC")],
        postgresql_where=sa.text("trashed_at IS NULL"),
    )
    op.create_index(
        "ix_assets_favorites",
        "assets",
        ["library_id", sa.text("taken_at_sort DESC"), sa.text("id DESC")],
        postgresql_where=sa.text("favorite AND trashed_at IS NULL"),
    )

    # --- albums ----------------------------------------------------------------------------
    op.create_table(
        "albums",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("library_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("kind", sa.Text(), server_default="manual", nullable=False),
        sa.Column("cover_asset_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("created_by", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint("kind IN ('manual')", name=op.f("ck_albums_kind")),
        sa.CheckConstraint("length(name) BETWEEN 1 AND 200", name=op.f("ck_albums_name_length")),
        sa.ForeignKeyConstraint(
            ["library_id"],
            ["libraries.id"],
            name=op.f("fk_albums_library_id_libraries"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["cover_asset_id"],
            ["assets.id"],
            name=op.f("fk_albums_cover_asset_id_assets"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["created_by"],
            ["users.id"],
            name=op.f("fk_albums_created_by_users"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_albums")),
    )
    op.create_index(op.f("ix_albums_library_id"), "albums", ["library_id"])
    op.create_table(
        "album_assets",
        sa.Column("album_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("asset_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("library_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column(
            "added_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.ForeignKeyConstraint(
            ["album_id"],
            ["albums.id"],
            name=op.f("fk_album_assets_album_id_albums"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["asset_id"],
            ["assets.id"],
            name=op.f("fk_album_assets_asset_id_assets"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["library_id"],
            ["libraries.id"],
            name=op.f("fk_album_assets_library_id_libraries"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("album_id", "asset_id", name=op.f("pk_album_assets")),
    )
    op.create_index(op.f("ix_album_assets_asset_id"), "album_assets", ["asset_id"])
    op.create_index(op.f("ix_album_assets_library_id"), "album_assets", ["library_id"])

    # --- change log ------------------------------------------------------------------------
    op.create_table(
        "library_sequences",
        sa.Column("library_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("last_seq", sa.BigInteger(), server_default=sa.text("0"), nullable=False),
        sa.ForeignKeyConstraint(
            ["library_id"],
            ["libraries.id"],
            name=op.f("fk_library_sequences_library_id_libraries"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("library_id", name=op.f("pk_library_sequences")),
    )
    op.create_table(
        "library_changes",
        sa.Column("library_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("entity", sa.Text(), nullable=False),
        sa.Column("entity_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("op", sa.Text(), nullable=False),
        sa.Column("seq", sa.BigInteger(), nullable=False),
        sa.Column(
            "changed_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint("entity IN ('asset', 'album')", name=op.f("ck_library_changes_entity")),
        sa.CheckConstraint("op IN ('upsert', 'delete')", name=op.f("ck_library_changes_op")),
        sa.ForeignKeyConstraint(
            ["library_id"],
            ["libraries.id"],
            name=op.f("fk_library_changes_library_id_libraries"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint(
            "library_id", "entity", "entity_id", name=op.f("pk_library_changes")
        ),
    )
    op.create_index("ix_library_changes_library_id_seq", "library_changes", ["library_id", "seq"])
    op.execute(CHANGE_FUNCTION)
    for name, table, events, when in CHANGE_TRIGGERS:
        condition = f" WHEN ({when})" if when else ""
        op.execute(
            f"CREATE CONSTRAINT TRIGGER {name} AFTER {events} ON {table} "
            f"DEFERRABLE INITIALLY DEFERRED FOR EACH ROW{condition} "
            "EXECUTE FUNCTION op_record_change()"
        )


def downgrade() -> None:
    for name, table, _events, _when in CHANGE_TRIGGERS:
        op.execute(f"DROP TRIGGER IF EXISTS {name} ON {table}")
    op.execute("DROP FUNCTION op_record_change()")
    op.drop_index("ix_library_changes_library_id_seq", table_name="library_changes")
    op.drop_table("library_changes")
    op.drop_table("library_sequences")
    op.drop_index(op.f("ix_album_assets_library_id"), table_name="album_assets")
    op.drop_index(op.f("ix_album_assets_asset_id"), table_name="album_assets")
    op.drop_table("album_assets")
    op.drop_index(op.f("ix_albums_library_id"), table_name="albums")
    op.drop_table("albums")
    op.drop_index("ix_assets_favorites", table_name="assets")
    op.drop_index("ix_assets_timeline", table_name="assets")
    op.execute("DROP TRIGGER op_assets_touch ON assets")
    op.execute("DROP FUNCTION op_assets_touch()")
    op.drop_column("assets", "taken_at_sort")
    op.drop_column("assets", "updated_at")
