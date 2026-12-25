"""Smart search, people and text in photos: their switches, and which photos still have to be
looked at.

Three levels of switches (docs/design/search-and-people.md, section 2): the operator's
(``OPENPHOTOS_SMART_SEARCH``, ``OPENPHOTOS_FACES``, ``OPENPHOTOS_TEXT``), the owner's and, for
people, one for each library. The last two are rows in ``settings``. No row means on, but for text
``TEXT_ON_BY_DEFAULT``.

What is missing is not written down anywhere, it is read from what is there: a photo without a
vector or a text of the current model, or without a finished ``faces`` job. So whatever goes away,
by a restored backup or a new model, is made again without any bookkeeping.

A handler must keep to that: an ``embed`` job that succeeds has written at least one vector, a
``text`` job a row, if only to say that there is no text, and a
``faces`` job that succeeds leaves no face without a vector (apart from forgotten ones). Otherwise
``fill`` queues the photo again, once an hour.

The database may be far away: every function here is one statement.
"""

import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import (
    ARRAY,
    ColumnElement,
    Integer,
    Text,
    and_,
    bindparam,
    exists,
    literal_column,
    text,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.ext.asyncio import AsyncSession

from openphotos.config import Settings
from openphotos.db.models import Setting
from openphotos.jobs import queue
from openphotos.jobs.stages import (
    STAGE_EMBED,
    STAGE_FACES,
    STAGE_ML_BACKFILL,
    STAGE_PEOPLE_GROUP,
    STAGE_TEXT,
    STAGE_THUMB,
    STAGE_VIDEO,
)
from openphotos.jobs.wake import request_wake
from openphotos.ml import manifest

SETTING_PAUSED = "ml.paused"
NOTICE_VERSION = 1
#: Whether text in photos is read before the owner has said anything about it.
TEXT_ON_BY_DEFAULT = False


@dataclass(frozen=True)
class Feature:
    name: str  # in the manifest, in ``ml_progress`` and in the API
    stage: str  # looks at one photo
    stages: tuple[str, ...]  # all its work
    by_default: bool = True  # what the owner's switch is before anybody touches it
    photos_only: bool = False

    @property
    def setting(self) -> str:
        return f"ml.{self.name}"

    def library_setting(self, library_id: uuid.UUID) -> str:
        return f"{self.setting}.{library_id}"

    @property
    def model(self) -> str:
        return manifest.model(self.name).model

    def allowed(self, settings: Settings) -> bool:
        """The operator's switch."""
        switches = {
            "search": settings.smart_search,
            "people": settings.faces,
            "text": settings.text,
        }
        return switches[self.name] == "on"

    @property
    def version(self) -> str:
        from openphotos.jobs.registry import load_handlers

        spec = load_handlers().get(self.stage)
        return spec.version if spec else ""


SEARCH = Feature("search", STAGE_EMBED, (STAGE_EMBED,))
PEOPLE = Feature("people", STAGE_FACES, (STAGE_FACES, STAGE_PEOPLE_GROUP))
TEXT = Feature("text", STAGE_TEXT, (STAGE_TEXT,), by_default=TEXT_ON_BY_DEFAULT, photos_only=True)
FEATURES = (SEARCH, PEOPLE, TEXT)


def notice_setting(user_id: uuid.UUID) -> str:
    return f"ml.notice.{user_id}"


def available(settings: Settings) -> list[Feature]:
    """What the operator allows and this version can do."""
    from openphotos.jobs.registry import load_handlers

    handlers = load_handlers()
    return [f for f in FEATURES if f.allowed(settings) and f.stage in handlers]


# --- SQL shared by the statements below ------------------------------------------------------
# ``a`` is a row of ``assets``. The f-strings hold these constants only, never a caller's input.

# A photo that Photos shows (``library.pairs``), whose picture is ready.
LISTED = """a.trashed_at IS NULL AND NOT (a.is_raw AND a.paired_with IS NOT NULL AND EXISTS (
    SELECT 1 FROM assets p WHERE p.id = a.paired_with AND p.trashed_at IS NULL))"""
_COUNTS = f"{LISTED} AND a.preview_status = 'ready'"
# Just uploaded: its picture is still to be made. Without such a job it has failed for good.
_COMING = f"""{LISTED} AND a.preview_status IS NULL AND EXISTS (
    SELECT 1 FROM jobs c WHERE c.asset_id = a.id AND c.stage IN ('{STAGE_THUMB}', '{STAGE_VIDEO}')
        AND c.status IN ('queued', 'running'))"""  # noqa: S608


def _kinds(feature: Feature) -> str:
    return " AND a.kind = 'photo'" if feature.photos_only else ""


def _names(features: list[Feature]) -> str:
    """For ``IN``, which may not be empty."""
    return ", ".join(f"'{f.name}'" for f in features) or "NULL"


_MISSING = {
    SEARCH.name: """NOT EXISTS (
    SELECT 1 FROM asset_vectors v WHERE v.asset_id = a.id AND v.model = :search_model)""",
    PEOPLE.name: """(NOT EXISTS (
    SELECT 1 FROM jobs d WHERE d.asset_id = a.id AND d.stage = 'faces'
        AND d.status = 'succeeded' AND d.model_version = :people_version)
    OR EXISTS (
    SELECT 1 FROM faces f WHERE f.asset_id = a.id AND f.forgotten_at IS NULL AND NOT EXISTS (
        SELECT 1 FROM face_vectors v WHERE v.face_id = f.id AND v.model = :people_model)))""",
    TEXT.name: """NOT EXISTS (
    SELECT 1 FROM asset_texts t WHERE t.asset_id = a.id AND t.model = :text_model)""",
}


def _dead(name: str) -> str:
    return f"""EXISTS (
    SELECT 1 FROM jobs d WHERE d.asset_id = a.id AND d.stage = :{name}_stage
        AND d.status = 'dead' AND d.model_version = :{name}_version)"""  # noqa: S608


def _library_on(name: str) -> str:
    return f"""NOT EXISTS (
    SELECT 1 FROM settings s
    WHERE s.key = 'ml.{name}.' || a.library_id AND s.value = 'false'::jsonb)"""  # noqa: S608


def _params(feature: Feature) -> dict[str, Any]:
    return {
        f"{feature.name}_model": feature.model,
        f"{feature.name}_version": feature.version,
        f"{feature.name}_stage": feature.stage,
    }


def _run(sql: str, params: dict[str, Any]) -> tuple[Any, dict[str, Any]]:
    """Leaves out the parameters that the statement does not have."""
    return text(sql), {k: v for k, v in params.items() if f":{k}" in sql}


# --- reading ---------------------------------------------------------------------------------


@dataclass(frozen=True)
class Counts:
    """Photos of one library."""

    total: int  # with those that still wait for their preview
    missing: int  # these too, and the ``failed`` ones
    failed: int


@dataclass(frozen=True)
class Overview:
    settings: dict[str, Any]
    progress: dict[str, dict[str, Any]]  # rows of ``ml_progress``, with ``age`` in seconds
    mine: dict[str, Counts]
    left: dict[str, int]  # on the whole server, without what failed
    live: dict[str, int]  # jobs queued or running

    def on(self, feature: Feature) -> bool:
        """The owner's switch."""
        said = self.settings.get(feature.setting)
        return feature.by_default if said is None else said is not False

    def on_for(self, feature: Feature, library_id: uuid.UUID) -> bool:
        return self.settings.get(feature.library_setting(library_id)) is not False

    @property
    def paused(self) -> bool:
        return self.settings.get(SETTING_PAUSED) is True


async def overview(
    db: AsyncSession,
    features: list[Feature],
    *,
    library_id: uuid.UUID | None = None,
    user_id: uuid.UUID | None = None,
    server: bool = False,
) -> Overview:
    """The switches and the progress; the counts of ``library_id``; what is left on the
    ``server``."""
    keys = [SETTING_PAUSED, *(f.setting for f in FEATURES)]
    if library_id is not None:
        keys += [f.library_setting(library_id) for f in FEATURES]
    if user_id is not None:
        keys.append(notice_setting(user_id))
    params: dict[str, Any] = {"keys": keys, "library": library_id}
    columns = [
        "(SELECT jsonb_object_agg(key, value) FROM settings WHERE key = ANY(:keys)) AS settings",
        "(SELECT jsonb_object_agg(p.feature, to_jsonb(p) || jsonb_build_object('age', "
        "extract(epoch FROM now() - p.updated_at))) FROM ml_progress p) AS progress",
    ]
    for f in features:
        params |= _params(f)
        missing, dead = _MISSING[f.name], _dead(f.name)
        if library_id is not None:
            columns.append(
                f"(SELECT jsonb_build_array(count(*), count(*) FILTER (WHERE m), "  # noqa: S608
                f"count(*) FILTER (WHERE m AND {dead})) "
                f"FROM (SELECT a.id, {missing} AS m FROM assets a "
                f"WHERE a.library_id = :library{_kinds(f)} "
                f"AND ({_COUNTS} OR {_COMING})) a) AS mine_{f.name}"
            )
        if server:
            columns.append(
                f"(SELECT count(*) FROM assets a WHERE {_COUNTS}{_kinds(f)} AND {missing} "  # noqa: S608
                f"AND NOT {dead} AND {_library_on(f.name)}) AS left_{f.name}"
            )
            columns.append(
                f"(SELECT count(*) FROM jobs WHERE stage = :{f.name}_stage "  # noqa: S608
                f"AND status IN ('queued', 'running')) AS live_{f.name}"
            )
    statement, values = _run("SELECT " + ", ".join(columns), params)
    statement = statement.bindparams(bindparam("keys", type_=ARRAY(Text)))
    if "library" in values:
        statement = statement.bindparams(bindparam("library", type_=UUID(as_uuid=True)))
    row = (await db.execute(statement, values)).one()._mapping
    return Overview(
        settings=row["settings"] or {},
        progress=row["progress"] or {},
        mine={f.name: Counts(*row[f"mine_{f.name}"]) for f in features}
        if library_id is not None
        else {},
        left={f.name: row[f"left_{f.name}"] for f in features} if server else {},
        live={f.name: row[f"live_{f.name}"] for f in features} if server else {},
    )


_WANTED = f"""
SELECT ({{feature}} IN ({_names([f for f in FEATURES if f.by_default])}) OR EXISTS (
    SELECT 1 FROM settings s WHERE s.key = 'ml.' || {{feature}} AND s.value = 'true'::jsonb)
) AND NOT EXISTS (
    SELECT 1 FROM settings s WHERE
        (s.key IN ('ml.' || {{feature}}, 'ml.' || {{feature}} || '.' || {{library}})
            AND s.value = 'false'::jsonb)
        OR (s.key = 'ml.paused' AND s.value = 'true'::jsonb)
) AND NOT EXISTS (
    SELECT 1 FROM ml_progress p WHERE p.feature = {{feature}} AND p.state = 'needs_ok'
)"""  # noqa: S608


async def wanted(db: AsyncSession, feature: Feature, library_id: uuid.UUID) -> bool:
    """Whether a job of the feature should go on: on for the server and the library, not paused, and
    not waiting for the owner's word about the cost."""
    sql = _WANTED.format(feature="CAST(:feature AS text)", library="CAST(:library AS text)")
    return bool(await db.scalar(text(sql), {"feature": feature.name, "library": str(library_id)}))


def switched_on(feature: Feature, library_id: uuid.UUID) -> ColumnElement[bool]:
    """The owner's switch and the library's, for a statement that shows what the feature has made.
    A paused feature is still on."""
    off = exists().where(
        Setting.key.in_([feature.setting, feature.library_setting(library_id)]),
        Setting.value == literal_column("'false'::jsonb"),
    )
    if feature.by_default:
        return ~off
    said_so = Setting.key == feature.setting, Setting.value == literal_column("'true'::jsonb")
    return and_(exists().where(*said_so), ~off)


# --- queueing --------------------------------------------------------------------------------

_QUEUE_NEW = text(
    f"""
INSERT INTO jobs (id, library_id, asset_id, stage, status, priority, model_version, max_attempts,
                  run_after, created_at, updated_at)
SELECT gen_random_uuid(), a.library_id, a.id, w.stage, 'queued', :priority, w.version, w.attempts,
       :now, :now, :now
FROM assets a CROSS JOIN unnest(:features, :stages, :versions, :attempts)
    AS w(feature, stage, version, attempts)
WHERE a.id = :asset AND {LISTED}
  AND (a.kind = 'photo' OR w.feature NOT IN ({_names([f for f in FEATURES if f.photos_only])}))
  AND ({_WANTED.format(feature="w.feature", library="a.library_id")})
ON CONFLICT (asset_id, stage) WHERE asset_id IS NOT NULL DO NOTHING
"""  # noqa: S608
).bindparams(
    bindparam("features", type_=ARRAY(Text)),
    bindparam("stages", type_=ARRAY(Text)),
    bindparam("versions", type_=ARRAY(Text)),
    bindparam("attempts", type_=ARRAY(Integer)),
    bindparam("asset", type_=UUID(as_uuid=True)),
)


async def queue_new(
    db: AsyncSession, settings: Settings, asset_id: uuid.UUID, *, priority: int = queue.PRIORITY_ML
) -> None:
    """For a photo or video whose pictures were just made. Joins the caller's transaction. No
    notification: the caller is a job, and the worker looks at the queue when it ends."""
    from openphotos.jobs.registry import load_handlers

    found = available(settings)
    if not found:
        return
    specs = [load_handlers()[f.stage] for f in found]
    await db.execute(
        _QUEUE_NEW,
        {
            "features": [f.name for f in found],
            "stages": [s.stage for s in specs],
            "versions": [s.version for s in specs],
            "attempts": [s.max_attempts for s in specs],
            "asset": asset_id,
            "priority": priority,
            "now": queue.utcnow(),
        },
    )


async def fill(
    db: AsyncSession, feature: Feature, limit: int, *, now: datetime | None = None
) -> int:
    """Queue up to ``limit`` of the photos that are missing, the newest first. Not those that failed
    with this version of the handler. Returns how many."""
    from openphotos.jobs.registry import load_handlers

    if limit < 1:
        return 0
    spec = load_handlers()[feature.stage]
    sql = f"""
INSERT INTO jobs (id, library_id, asset_id, stage, status, priority, model_version, max_attempts,
                  run_after, created_at, updated_at)
SELECT gen_random_uuid(), a.library_id, a.id, :{feature.name}_stage, 'queued', :priority,
       :{feature.name}_version, :attempts, :now, :now, :now
FROM assets a LEFT JOIN jobs j ON j.asset_id = a.id AND j.stage = :{feature.name}_stage
WHERE {_COUNTS}{_kinds(feature)} AND {_library_on(feature.name)} AND {_MISSING[feature.name]}
  AND (j.id IS NULL OR j.status = 'cancelled'
       OR (j.status IN ('succeeded', 'dead')
           AND j.model_version IS DISTINCT FROM :{feature.name}_version)
       OR (j.status = 'succeeded' AND j.updated_at < CAST(:now AS timestamptz) - interval '1 hour'))
ORDER BY COALESCE(a.taken_at_local, a.uploaded_at AT TIME ZONE 'UTC') DESC, a.id
LIMIT :limit
ON CONFLICT (asset_id, stage) WHERE asset_id IS NOT NULL DO UPDATE SET
    status = 'queued', priority = EXCLUDED.priority, model_version = EXCLUDED.model_version,
    max_attempts = EXCLUDED.max_attempts, attempts = 0, error = NULL, locked_by = NULL,
    lease_expires_at = NULL, run_after = EXCLUDED.run_after, updated_at = EXCLUDED.updated_at
    WHERE jobs.status NOT IN ('queued', 'running')
RETURNING id"""  # noqa: S608
    statement, params = _run(
        sql,
        _params(feature)
        | {
            "priority": queue.PRIORITY_BACKFILL,
            "attempts": spec.max_attempts,
            "limit": limit,
            "now": now or queue.utcnow(),
        },
    )
    return len((await db.execute(statement, params)).all())


async def regroup(db: AsyncSession) -> int:
    """Queue the groupings that did not happen because people was off or paused, and those of an
    older version. Returns how many."""
    from openphotos.jobs.registry import load_handlers

    spec = load_handlers().get(STAGE_PEOPLE_GROUP)
    if spec is None:
        return 0
    found = await db.execute(
        text(
            f"""
UPDATE jobs a SET status = 'queued', attempts = 0, error = NULL, run_after = :now,
                  model_version = :version, updated_at = :now
WHERE a.stage = :stage AND {_library_on(PEOPLE.name)}
  AND (a.status = 'cancelled'
       OR (a.status IN ('succeeded', 'dead') AND a.model_version IS DISTINCT FROM :version))
RETURNING a.id"""  # noqa: S608
        ),
        {"stage": STAGE_PEOPLE_GROUP, "version": spec.version, "now": queue.utcnow()},
    )
    return len(found.all())


async def cancel_queued(
    db: AsyncSession, features: list[Feature], *, library_id: uuid.UUID | None = None
) -> None:
    """Take waiting jobs out of the queue, so that the worker can sleep. One that runs finishes."""
    await db.execute(
        text(
            "UPDATE jobs SET status = 'cancelled', updated_at = :now "
            "WHERE status = 'queued' AND stage = ANY(:stages) "
            "AND (CAST(:library AS uuid) IS NULL OR library_id = :library)"
        ).bindparams(
            bindparam("stages", type_=ARRAY(Text)), bindparam("library", type_=UUID(as_uuid=True))
        ),
        {
            "stages": [s for f in features for s in f.stages],
            "library": library_id,
            "now": queue.utcnow(),
        },
    )


async def arm_backfill(db: AsyncSession) -> None:
    """Have ``ml-backfill`` look now, and start a sleeping worker for it."""
    await db.execute(
        text(
            """
WITH again AS (
    UPDATE jobs SET status = 'queued', attempts = 0, error = NULL, run_after = :now,
                    updated_at = :now
    WHERE stage = :stage AND status IN ('succeeded', 'dead', 'cancelled')
), first AS (
    INSERT INTO jobs (id, library_id, stage, status, priority, run_after, created_at, updated_at)
    SELECT gen_random_uuid(), l.id, :stage, 'queued', :priority, :now, :now, :now
    FROM libraries l WHERE NOT EXISTS (SELECT 1 FROM jobs WHERE stage = :stage)
    ORDER BY l.created_at, l.id LIMIT 1
)
SELECT pg_notify(:channel, :stage)
"""
        ),
        {
            "stage": STAGE_ML_BACKFILL,
            "priority": queue.PRIORITY_BACKFILL,
            "channel": queue.NOTIFY_CHANNEL,
            "now": queue.utcnow(),
        },
    )
    request_wake()
