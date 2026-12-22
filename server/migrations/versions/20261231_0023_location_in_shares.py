"""Location in shared albums: the choices, and how to send a file without it (OP-063).

Revision ID: 0023
Revises: 0022
Create Date: 2026-12-31

* ``album_shares`` gets four flags, all off, for existing shares too: ``include_location`` and
  ``send_uncleaned`` (the owner's choice for this person) and ``own_location`` and
  ``own_uncleaned`` (this person's choice about the photos they added).
* ``asset_location_plans``: per photo in a shared album, the bytes to overwrite when the original
  is sent without its location. The ``location-check`` job fills it; nothing is written here.
* ``op_album_notify_location``: since 0021 a change of nothing but a photo's location tells nobody
  in a shared album, because the event would say that there is one. This trigger tells exactly the
  people who may know it (``openphotos.sharing.location``), by name (``user`` in the payload).
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0023"
down_revision: str | None = "0022"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# As in 0021: what is about the location, and what follows any change.
LOCATION_COLUMNS = (
    "place_id",
    "place_version",
    "gps_lat",
    "gps_lon",
    "gps_alt",
    "gps_source",
    "rev",
    "updated_at",
)
_LIST = ", ".join(f"'{c}'" for c in LOCATION_COLUMNS)
# The complement of 0021's condition: the location changed, and nothing else did.
ONLY_LOCATION = (
    "(OLD.gps_lat, OLD.gps_lon, OLD.gps_alt, OLD.place_id) IS DISTINCT FROM "
    "(NEW.gps_lat, NEW.gps_lon, NEW.gps_alt, NEW.place_id) "
    f"AND (to_jsonb(OLD) - ARRAY[{_LIST}]) IS NOT DISTINCT FROM (to_jsonb(NEW) - ARRAY[{_LIST}])"
)

# Runs at commit, on the current state. ``held``: the shared albums with the photo or its RAW+JPEG
# partner. ``seen``: who sees them, their owners included. ``knows``: who may know the location,
# through any of those albums (it then shows in all of them).
NOTIFY_FUNCTION = """
CREATE FUNCTION op_album_notify_location() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    r record;
BEGIN
    IF NOT EXISTS (SELECT 1 FROM album_shares WHERE include_location OR own_location) THEN
        RETURN NULL;  -- the usual case, and cheap while a whole library is given its places
    END IF;
    FOR r IN
        WITH photo AS (
            SELECT a.id, a.paired_with, a.library_id, l.owner_id
            FROM assets a JOIN libraries l ON l.id = a.library_id
            WHERE a.id = NEW.id AND a.trashed_at IS NULL
        ), held AS (
            SELECT DISTINCT al.id AS album_id, al.library_id, l.owner_id
            FROM photo p
            JOIN album_assets aa ON aa.asset_id = p.id OR aa.asset_id = p.paired_with
            JOIN albums al ON al.id = aa.album_id
            JOIN libraries l ON l.id = al.library_id
        ), seen AS (
            SELECT h.album_id, h.library_id, s.user_id
            FROM held h JOIN album_shares s ON s.album_id = h.album_id
            WHERE s.user_id IS NOT NULL
            UNION
            SELECT h.album_id, h.library_id, h.owner_id FROM held h
        ), knows AS (
            SELECT s.user_id
            FROM held h
            JOIN photo p ON p.library_id = h.library_id
            JOIN album_shares s ON s.album_id = h.album_id
            WHERE s.include_location AND s.user_id IS NOT NULL
            UNION
            SELECT v.user_id
            FROM seen v
            JOIN album_shares s ON s.album_id = v.album_id
            JOIN photo p ON p.owner_id = s.user_id
            WHERE s.own_location
        )
        SELECT v.album_id, v.library_id, v.user_id, p.library_id <> v.library_id AS is_foreign
        FROM seen v CROSS JOIN photo p
        WHERE v.user_id <> p.owner_id AND v.user_id IN (SELECT k.user_id FROM knows k)
    LOOP
        PERFORM pg_notify('openphotos_album', json_build_object(
            'album', r.album_id, 'library', r.library_id, 'entity', 'asset', 'id', NEW.id,
            'op', 'upsert', 'user', r.user_id, 'foreign', r.is_foreign)::text);
    END LOOP;
    RETURN NULL;
END
$$
"""

FLAGS = ("include_location", "send_uncleaned", "own_location", "own_uncleaned")


def upgrade() -> None:
    for name in FLAGS:
        op.add_column(
            "album_shares",
            sa.Column(name, sa.Boolean(), server_default=sa.text("false"), nullable=False),
        )
    op.create_table(
        "asset_location_plans",
        sa.Column("asset_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("library_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("verdict", sa.Text(), nullable=False),
        sa.Column("patches", sa.LargeBinary(), nullable=True),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "verdict IN ('clean', 'patched', 'unsafe')",
            name=op.f("ck_asset_location_plans_verdict"),
        ),
        sa.CheckConstraint(
            "(verdict = 'patched') = (patches IS NOT NULL)",
            name=op.f("ck_asset_location_plans_patches"),
        ),
        sa.ForeignKeyConstraint(
            ["asset_id"],
            ["assets.id"],
            name=op.f("fk_asset_location_plans_asset_id_assets"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["library_id"],
            ["libraries.id"],
            name=op.f("fk_asset_location_plans_library_id_libraries"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("asset_id", name=op.f("pk_asset_location_plans")),
    )
    op.create_index(
        op.f("ix_asset_location_plans_library_id"), "asset_location_plans", ["library_id"]
    )
    op.execute(NOTIFY_FUNCTION)
    op.execute(
        "CREATE CONSTRAINT TRIGGER op_album_notify_location AFTER UPDATE ON assets "
        f"DEFERRABLE INITIALLY DEFERRED FOR EACH ROW WHEN ({ONLY_LOCATION}) "
        "EXECUTE FUNCTION op_album_notify_location()"
    )


def downgrade() -> None:
    op.execute("DROP TRIGGER op_album_notify_location ON assets")
    op.execute("DROP FUNCTION op_album_notify_location()")
    op.drop_index(op.f("ix_asset_location_plans_library_id"), table_name="asset_location_plans")
    op.drop_table("asset_location_plans")
    for name in reversed(FLAGS):
        op.drop_column("album_shares", name)
