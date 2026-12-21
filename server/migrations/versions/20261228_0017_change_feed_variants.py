"""The change feed follows variant versions and the albums that hold an asset.

Revision ID: 0017
Revises: 0016
Create Date: 2026-12-28

Two gaps in the change feed (0013) are closed:

* An asset row carries ``variants``, the version (the stored object's id) of each derivative. A
  re-made thumbnail or preview replaces ``stored_objects`` rows and may leave ``assets``
  untouched, so clients kept stale versions. ``stored_objects`` now has the same deferred triggers
  as ``asset_videos``: a change to one of an asset's objects records the asset.
* An album's count and automatic cover come from the assets in it. Recording an asset (a
  thumbnail made again, trashed, restored, a video status) now also records every album that
  holds it, in the album's own library, so the owner of a shared album hears about a contributor's
  asset too. Changes that cannot alter an album (a favorite, a rating) leave albums alone.

``op_album_notify`` (0016) gets the same ``stored_objects`` trigger, for shared-album recipients.
"""

import importlib.util
from collections.abc import Sequence
from pathlib import Path
from types import ModuleType

from alembic import op

revision: str = "0017"
down_revision: str | None = "0016"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Numbers one change, records it (compacted: one row per entity) and NOTIFYs.
LOG_FUNCTION = """
CREATE OR REPLACE FUNCTION op_log_change(lib uuid, ent text, eid uuid)
RETURNS void LANGUAGE plpgsql AS $$
DECLARE
    kind text;
    s bigint;
BEGIN
    -- The library itself may be going away (its owner was deleted): nothing to record.
    PERFORM 1 FROM libraries WHERE id = lib;
    IF NOT FOUND THEN
        RETURN;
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
END
$$
"""

# Runs at commit (deferred), once per changed row. The outcome is read from the current state,
# not from the row images, so cascades and several changes in one transaction end up right.
CHANGE_FUNCTION = """
CREATE OR REPLACE FUNCTION op_record_change() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    rec record;
    lib uuid;
    ent text;
    eid uuid;
    r record;
    moves_album boolean := true;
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
        IF TG_OP = 'UPDATE' THEN
            -- Only what an album shows of its assets: whether it counts, where it sorts, its
            -- thumbnail and its RAW+JPEG partner.
            moves_album := OLD.trashed_at IS DISTINCT FROM NEW.trashed_at
                OR OLD.taken_at_sort IS DISTINCT FROM NEW.taken_at_sort
                OR OLD.paired_with IS DISTINCT FROM NEW.paired_with
                OR OLD.preview_status IS DISTINCT FROM NEW.preview_status
                OR OLD.kind IS DISTINCT FROM NEW.kind;
        END IF;
    ELSIF TG_TABLE_NAME = 'asset_videos' OR TG_TABLE_NAME = 'stored_objects' THEN
        ent := 'asset';
        eid := rec.asset_id;
    ELSIF TG_TABLE_NAME = 'albums' THEN
        ent := 'album';
        eid := rec.id;
    ELSE
        ent := 'album';
        eid := rec.album_id;
    END IF;
    IF eid IS NULL THEN
        RETURN NULL;  -- a stored object that belongs to no asset
    END IF;
    PERFORM op_log_change(lib, ent, eid);
    IF ent = 'asset' AND moves_album THEN
        -- Every album that holds the asset (or the other file of its RAW+JPEG pair), whichever
        -- library the album is in: a contributor's asset sits in the owner's album.
        FOR r IN
            SELECT DISTINCT m.album_id, al.library_id AS album_library
            FROM album_assets m
            JOIN albums al ON al.id = m.album_id
            WHERE m.asset_id = eid
               OR m.asset_id = (SELECT a.paired_with FROM assets a WHERE a.id = eid)
        LOOP
            PERFORM op_log_change(r.album_library, 'album', r.album_id);
        END LOOP;
    END IF;
    RETURN NULL;
END
$$
"""

# 0016's function, with ``stored_objects`` (whose asset id may be null) added.
NOTIFY_FUNCTION = """
CREATE OR REPLACE FUNCTION op_album_notify() RETURNS trigger LANGUAGE plpgsql AS $$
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
    -- assets, asset_videos and stored_objects: every shared album that holds the asset or its
    -- RAW+JPEG partner.
    IF TG_TABLE_NAME = 'assets' THEN
        eid := rec.id;
    ELSE
        eid := rec.asset_id;
    END IF;
    IF eid IS NULL THEN
        RETURN NULL;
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

# (trigger name, function, events, when)
TRIGGERS = (
    ("op_changes_write", "op_record_change", "INSERT OR DELETE", None),
    ("op_changes_update", "op_record_change", "UPDATE", "OLD.* IS DISTINCT FROM NEW.*"),
    ("op_album_notify_write", "op_album_notify", "INSERT OR DELETE", None),
    ("op_album_notify_update", "op_album_notify", "UPDATE", "OLD.* IS DISTINCT FROM NEW.*"),
)


def _earlier(filename: str) -> ModuleType:
    path = Path(__file__).with_name(filename)
    spec = importlib.util.spec_from_file_location(filename.removesuffix(".py"), path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load {filename}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _create_or_replace(statement: str) -> str:
    return statement.replace("CREATE FUNCTION", "CREATE OR REPLACE FUNCTION", 1)


def upgrade() -> None:
    # The functions are replaced in place; only the stored_objects triggers are new.
    op.execute(LOG_FUNCTION)
    op.execute(CHANGE_FUNCTION)
    op.execute(NOTIFY_FUNCTION)
    for name, function, events, when in TRIGGERS:
        condition = f" WHEN ({when})" if when else ""
        op.execute(
            f"CREATE CONSTRAINT TRIGGER {name} AFTER {events} ON stored_objects "
            f"DEFERRABLE INITIALLY DEFERRED FOR EACH ROW{condition} "
            f"EXECUTE FUNCTION {function}()"
        )


def downgrade() -> None:
    for name, _function, _events, _when in TRIGGERS:
        op.execute(f"DROP TRIGGER IF EXISTS {name} ON stored_objects")
    op.execute(_create_or_replace(_earlier("20261225_0013_library.py").CHANGE_FUNCTION))
    op.execute(_create_or_replace(_earlier("20261227_0016_album_shares.py").NOTIFY_FUNCTION))
    op.execute("DROP FUNCTION op_log_change(uuid, text, uuid)")
