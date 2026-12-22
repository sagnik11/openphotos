"""Place names: the place of each asset, and each library's own names (OP-025, OP-046).

Revision ID: 0021
Revises: 0020
Create Date: 2026-12-31

* ``assets.place_id`` and ``assets.place_version``, and an index for the place filter and counts.
* ``places``: the countries, regions and cities that photos of this server are in. It is filled
  from the gazetteer in the image as photos are placed; the gazetteer itself stays out of the
  database.
* ``place_names`` (a library's own names for them) and ``personal_places`` ("Home": a point and a
  radius).
* ``op_assets_touch`` clears the place of an asset whose position changes, so whatever changes a
  position, no old place name stays on it; the backfill then places it again.
* The trigger that tells the people of a shared album about a changed asset no longer fires when
  only the location changed. They may not see the location of someone else's photo, and an event
  with nothing new in the row would say that it has one.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0021"
down_revision: str | None = "0020"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# 0013's function; ``CLEAR_PLACE`` is what this revision adds.
TOUCH_FUNCTION = """
CREATE OR REPLACE FUNCTION op_assets_touch() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    NEW.taken_at_sort := COALESCE(NEW.taken_at_local, NEW.uploaded_at AT TIME ZONE 'UTC');
    IF TG_OP = 'UPDATE' THEN{clear_place}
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
CLEAR_PLACE = """
        IF (NEW.gps_lat, NEW.gps_lon) IS DISTINCT FROM (OLD.gps_lat, OLD.gps_lon) THEN
            NEW.place_id := NULL;
            NEW.place_version := NULL;
        END IF;"""

LOCATION_COLUMNS = (
    "place_id",
    "place_version",
    "gps_lat",
    "gps_lon",
    "gps_alt",
    "gps_source",
    # These two follow any change, so on their own they say nothing.
    "rev",
    "updated_at",
)
_LIST = ", ".join(f"'{c}'" for c in LOCATION_COLUMNS)
NOTIFY_WHEN_OLD = "OLD.* IS DISTINCT FROM NEW.*"
NOTIFY_WHEN = (
    f"{NOTIFY_WHEN_OLD} AND (to_jsonb(OLD) - ARRAY[{_LIST}]) "
    f"IS DISTINCT FROM (to_jsonb(NEW) - ARRAY[{_LIST}])"
)


def _notify_trigger(when: str) -> None:
    op.execute("DROP TRIGGER op_album_notify_update ON assets")
    op.execute(
        "CREATE CONSTRAINT TRIGGER op_album_notify_update AFTER UPDATE ON assets "
        f"DEFERRABLE INITIALLY DEFERRED FOR EACH ROW WHEN ({when}) "
        "EXECUTE FUNCTION op_album_notify()"
    )


def upgrade() -> None:
    op.create_table(
        "places",
        sa.Column("id", sa.Integer(), autoincrement=False, nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("country_code", sa.String(length=2), nullable=False),
        sa.Column("region_id", sa.Integer(), nullable=True),
        sa.Column("country_id", sa.Integer(), nullable=True),
        sa.Column("lat", sa.Float(), nullable=False),
        sa.Column("lon", sa.Float(), nullable=False),
        sa.CheckConstraint("kind IN ('country', 'region', 'city')", name=op.f("ck_places_kind")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_places")),
    )
    op.create_table(
        "place_names",
        sa.Column("library_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("place_id", sa.Integer(), autoincrement=False, nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.CheckConstraint(
            "length(name) BETWEEN 1 AND 200", name=op.f("ck_place_names_name_length")
        ),
        sa.ForeignKeyConstraint(
            ["library_id"],
            ["libraries.id"],
            name=op.f("fk_place_names_library_id_libraries"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("library_id", "place_id", name=op.f("pk_place_names")),
    )
    op.create_table(
        "personal_places",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("library_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("lat", sa.Float(), nullable=False),
        sa.Column("lon", sa.Float(), nullable=False),
        sa.Column("radius_m", sa.Integer(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint(
            "length(name) BETWEEN 1 AND 200", name=op.f("ck_personal_places_name_length")
        ),
        sa.CheckConstraint(
            "lat BETWEEN -90 AND 90 AND lon BETWEEN -180 AND 180",
            name=op.f("ck_personal_places_position"),
        ),
        sa.CheckConstraint("radius_m BETWEEN 25 AND 50000", name=op.f("ck_personal_places_radius")),
        sa.ForeignKeyConstraint(
            ["library_id"],
            ["libraries.id"],
            name=op.f("fk_personal_places_library_id_libraries"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_personal_places")),
    )
    op.create_index(op.f("ix_personal_places_library_id"), "personal_places", ["library_id"])

    op.add_column("assets", sa.Column("place_id", sa.Integer(), nullable=True))
    op.add_column("assets", sa.Column("place_version", sa.Text(), nullable=True))
    op.create_foreign_key(
        op.f("fk_assets_place_id_places"), "assets", "places", ["place_id"], ["id"]
    )
    op.create_index(
        "ix_assets_place",
        "assets",
        ["library_id", "place_id"],
        postgresql_where=sa.text("trashed_at IS NULL AND place_id IS NOT NULL"),
    )
    op.execute(TOUCH_FUNCTION.format(clear_place=CLEAR_PLACE))
    _notify_trigger(NOTIFY_WHEN)


def downgrade() -> None:
    _notify_trigger(NOTIFY_WHEN_OLD)
    op.execute(TOUCH_FUNCTION.format(clear_place=""))
    op.drop_index("ix_assets_place", table_name="assets")
    op.drop_constraint(op.f("fk_assets_place_id_places"), "assets", type_="foreignkey")
    op.drop_column("assets", "place_version")
    op.drop_column("assets", "place_id")
    op.drop_table("personal_places")
    op.drop_table("place_names")
    op.drop_table("places")
