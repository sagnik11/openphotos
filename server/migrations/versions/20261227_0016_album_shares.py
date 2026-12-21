"""Album sharing by email (SHR-5) and ZIP download links.

Revision ID: 0016
Revises: 0015
Create Date: 2026-12-27

``album_shares`` holds one row per (album, email). A share is pending while ``user_id`` is null:
nobody with that email has an account yet, and ``invite_id`` is the invite created for them. The
auth service attaches pending shares when the invite is accepted with the same email. Revoking
deletes the row.

``album_assets.library_id`` is the album's library from now on, also for an asset a contributor
added from their own library; ``assets.library_id`` says where the asset lives. (Until now the two
were always the same.)

``download_links`` holds the hash of a short-lived token for ``GET /api/downloads/{token}``.

Live updates for share recipients: deferred constraint triggers on ``album_shares``, ``albums``,
``album_assets``, ``assets`` and ``asset_videos`` ``NOTIFY openphotos_album`` at commit with
``{album, library, entity, id, op, user, foreign}``, for albums that have a recipient (and always
for a deleted album or share, whose rows are gone by then). They do not touch
``library_changes``: a recipient's own sync feed stays their own library.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0016"
down_revision: str | None = "0015"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

UUID = postgresql.UUID(as_uuid=True)

# Runs at commit (deferred), once per changed row, and reads the outcome from the current state.
NOTIFY_FUNCTION = """
CREATE FUNCTION op_album_notify() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    rec record;
    eid uuid;
    kind text;
    r record;
BEGIN
    IF TG_OP = 'DELETE' THEN
        rec := OLD;
    ELSE
        rec := NEW;
    END IF;
    IF TG_TABLE_NAME = 'album_shares' THEN
        PERFORM 1 FROM album_shares WHERE id = rec.id AND user_id IS NOT NULL;
        kind := CASE WHEN FOUND THEN 'upsert' ELSE 'delete' END;
        PERFORM pg_notify('openphotos_album', json_build_object(
            'album', rec.album_id, 'library', rec.library_id, 'entity', 'share', 'id', rec.id,
            'op', kind, 'user', rec.user_id, 'foreign', false)::text);
        RETURN NULL;
    END IF;
    IF TG_TABLE_NAME = 'albums' THEN
        PERFORM 1 FROM albums WHERE id = rec.id;
        kind := CASE WHEN FOUND THEN 'upsert' ELSE 'delete' END;
        IF kind = 'upsert' AND NOT EXISTS (
            SELECT 1 FROM album_shares WHERE album_id = rec.id AND user_id IS NOT NULL
        ) THEN
            RETURN NULL;
        END IF;
        PERFORM pg_notify('openphotos_album', json_build_object(
            'album', rec.id, 'library', rec.library_id, 'entity', 'album', 'id', rec.id,
            'op', kind, 'user', NULL, 'foreign', false)::text);
        RETURN NULL;
    END IF;
    IF TG_TABLE_NAME = 'album_assets' THEN
        IF NOT EXISTS (
            SELECT 1 FROM album_shares WHERE album_id = rec.album_id AND user_id IS NOT NULL
        ) THEN
            RETURN NULL;
        END IF;
        PERFORM 1 FROM album_assets WHERE album_id = rec.album_id AND asset_id = rec.asset_id;
        kind := CASE WHEN FOUND THEN 'upsert' ELSE 'delete' END;
        PERFORM pg_notify('openphotos_album', json_build_object(
            'album', rec.album_id, 'library', rec.library_id, 'entity', 'asset',
            'id', rec.asset_id, 'op', kind, 'user', NULL, 'foreign', false)::text);
        RETURN NULL;
    END IF;
    -- assets and asset_videos: every shared album that holds the asset or its RAW+JPEG partner.
    IF TG_TABLE_NAME = 'assets' THEN
        eid := rec.id;
    ELSE
        eid := rec.asset_id;
    END IF;
    PERFORM 1 FROM assets WHERE id = eid AND trashed_at IS NULL;
    kind := CASE WHEN FOUND THEN 'upsert' ELSE 'delete' END;
    FOR r IN
        SELECT DISTINCT aa.album_id, al.library_id AS album_library, a.library_id AS asset_library
        FROM assets a
        JOIN album_assets aa ON aa.asset_id = a.id OR aa.asset_id = a.paired_with
        JOIN albums al ON al.id = aa.album_id
        WHERE a.id = eid
          AND EXISTS (
              SELECT 1 FROM album_shares s WHERE s.album_id = aa.album_id AND s.user_id IS NOT NULL
          )
    LOOP
        PERFORM pg_notify('openphotos_album', json_build_object(
            'album', r.album_id, 'library', r.album_library, 'entity', 'asset', 'id', eid,
            'op', kind, 'user', NULL, 'foreign', r.asset_library <> r.album_library)::text);
    END LOOP;
    RETURN NULL;
END
$$
"""

# (trigger name, table, events, when)
NOTIFY_TRIGGERS = (
    ("op_album_notify_write", "album_shares", "INSERT OR DELETE", None),
    ("op_album_notify_update", "album_shares", "UPDATE", "OLD.* IS DISTINCT FROM NEW.*"),
    ("op_album_notify_write", "albums", "DELETE", None),
    ("op_album_notify_update", "albums", "UPDATE", "OLD.* IS DISTINCT FROM NEW.*"),
    ("op_album_notify_write", "album_assets", "INSERT OR DELETE", None),
    ("op_album_notify_update", "assets", "UPDATE", "OLD.* IS DISTINCT FROM NEW.*"),
    ("op_album_notify_write", "asset_videos", "INSERT OR DELETE", None),
    ("op_album_notify_update", "asset_videos", "UPDATE", "OLD.* IS DISTINCT FROM NEW.*"),
)


def upgrade() -> None:
    op.create_table(
        "album_shares",
        sa.Column("id", UUID, nullable=False),
        sa.Column("album_id", UUID, nullable=False),
        sa.Column("library_id", UUID, nullable=False),
        sa.Column("email", sa.Text(), nullable=False),
        sa.Column("user_id", UUID, nullable=True),
        sa.Column("role", sa.Text(), server_default="viewer", nullable=False),
        sa.Column("invite_id", UUID, nullable=True),
        sa.Column("created_by", UUID, nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column("accepted_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("role IN ('viewer', 'contributor')", name=op.f("ck_album_shares_role")),
        sa.CheckConstraint(
            "email = lower(btrim(email))", name=op.f("ck_album_shares_email_normalised")
        ),
        sa.CheckConstraint(
            "length(email) BETWEEN 3 AND 320", name=op.f("ck_album_shares_email_length")
        ),
        sa.CheckConstraint(
            "(user_id IS NULL) = (accepted_at IS NULL)", name=op.f("ck_album_shares_accepted")
        ),
        sa.ForeignKeyConstraint(
            ["album_id"],
            ["albums.id"],
            name=op.f("fk_album_shares_album_id_albums"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["library_id"],
            ["libraries.id"],
            name=op.f("fk_album_shares_library_id_libraries"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_album_shares_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["invite_id"],
            ["invites.id"],
            name=op.f("fk_album_shares_invite_id_invites"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["created_by"],
            ["users.id"],
            name=op.f("fk_album_shares_created_by_users"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_album_shares")),
        sa.UniqueConstraint("album_id", "email", name=op.f("uq_album_shares_album_id_email")),
    )
    op.create_index(op.f("ix_album_shares_library_id"), "album_shares", ["library_id"])
    op.create_index(op.f("ix_album_shares_user_id"), "album_shares", ["user_id"])
    op.create_index(op.f("ix_album_shares_invite_id"), "album_shares", ["invite_id"])
    op.create_index(
        "ix_album_shares_email_pending",
        "album_shares",
        ["email"],
        postgresql_where=sa.text("user_id IS NULL"),
    )

    op.create_table(
        "download_links",
        sa.Column("id", UUID, nullable=False),
        sa.Column("token_hash", sa.LargeBinary(), nullable=False),
        sa.Column("user_id", UUID, nullable=False),
        sa.Column("album_id", UUID, nullable=True),
        sa.Column("asset_ids", postgresql.ARRAY(UUID), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "(album_id IS NULL) <> (asset_ids IS NULL)", name=op.f("ck_download_links_one_scope")
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_download_links_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["album_id"],
            ["albums.id"],
            name=op.f("fk_download_links_album_id_albums"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_download_links")),
        sa.UniqueConstraint("token_hash", name=op.f("uq_download_links_token_hash")),
    )
    op.create_index(op.f("ix_download_links_user_id"), "download_links", ["user_id"])
    op.create_index(op.f("ix_download_links_expires_at"), "download_links", ["expires_at"])

    op.execute(NOTIFY_FUNCTION)
    for name, table, events, when in NOTIFY_TRIGGERS:
        condition = f" WHEN ({when})" if when else ""
        op.execute(
            f"CREATE CONSTRAINT TRIGGER {name} AFTER {events} ON {table} "
            f"DEFERRABLE INITIALLY DEFERRED FOR EACH ROW{condition} "
            "EXECUTE FUNCTION op_album_notify()"
        )


def downgrade() -> None:
    for name, table, _events, _when in NOTIFY_TRIGGERS:
        op.execute(f"DROP TRIGGER IF EXISTS {name} ON {table}")
    op.execute("DROP FUNCTION op_album_notify()")
    op.drop_index(op.f("ix_download_links_expires_at"), table_name="download_links")
    op.drop_index(op.f("ix_download_links_user_id"), table_name="download_links")
    op.drop_table("download_links")
    op.drop_index("ix_album_shares_email_pending", table_name="album_shares")
    op.drop_index(op.f("ix_album_shares_invite_id"), table_name="album_shares")
    op.drop_index(op.f("ix_album_shares_user_id"), table_name="album_shares")
    op.drop_index(op.f("ix_album_shares_library_id"), table_name="album_shares")
    op.drop_table("album_shares")
    # Contributors' assets leave the albums of other libraries (schema 0015 has no such rows).
    op.execute(
        "DELETE FROM album_assets aa USING assets a "
        "WHERE a.id = aa.asset_id AND a.library_id <> aa.library_id"
    )
