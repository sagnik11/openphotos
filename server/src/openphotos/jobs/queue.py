"""The Postgres job queue (03-architecture.md section 9.5): no broker, one table.

Every function takes an ``AsyncSession`` and does **not** commit: the caller owns the
transaction, so ``enqueue`` can join the transaction that inserts the asset (the job exists
if and only if the asset does). ``claim`` is one statement and must be committed at once by the
caller to publish the lease.

Time is a parameter (``now``, default the wall clock) so tests can drive leases and backoff.

Semantics, in short:

* One job per ``(asset_id, stage)`` (partial unique index). ``enqueue`` on an existing pair is a
  no-op for a live job and re-queues a finished one only when ``force`` is set or its recorded
  version differs from the new one. Jobs without an asset are never deduplicated.
* ``claim`` takes ``queued`` jobs whose ``run_after`` has passed, lowest ``priority`` number
  first, with ``FOR UPDATE SKIP LOCKED``, marks them ``running`` and counts the attempt.
* ``claim_due`` is the worker's: one statement for all its stages, each with its own limit and
  lease, so that looking for work costs one round trip however many stages there are.
* ``complete``, ``fail``, ``heartbeat`` and ``release`` are fenced by ``locked_by``: a worker that
  lost its lease (reclaimed, cancelled) changes nothing and learns it from the return value.
* ``fail`` re-queues with exponential backoff until ``attempts`` reaches ``max_attempts``, then
  the job is ``dead`` (the dead-letter state) and keeps its last error.
* ``reclaim_expired`` returns ``running`` jobs whose lease ran out to ``queued`` (or ``dead``).
* However a job ends (succeeded, dead or cancelled), the tokens of links that a mail has to contain
  (``invite_token``, ``reset_token``: ``sharing.mail``, ``auth.mail``) leave its payload.
* ``defer`` puts a running job back with a short delay and refunds the attempt: for a failure that
  is the instance's setup, not the job's (keys not ready, no bucket connected yet).
* ``revive_setup_dead`` re-queues dead jobs whose recorded error is such a setup failure (from
  before ``defer`` existed); ``dead_reason`` names it for the admin API.
"""

import re
import uuid
from collections.abc import Collection, Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import ARRAY, Boolean, DateTime, Double, Integer, Text, bindparam, text
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.ext.asyncio import AsyncSession

from openphotos.ids import uuid7
from openphotos.jobs.wake import request_wake

NOTIFY_CHANNEL = "openphotos_jobs"

# Lower number is claimed first. A fresh upload always jumps ahead of a backlog re-index.
PRIORITY_FRESH = 10  # store, metadata, thumb for a new upload
PRIORITY_DERIVED = 20  # place, event
PRIORITY_VIDEO = 22  # makes the poster too, which is the video's thumbnail
PRIORITY_PREVIEW = 25  # the large preview of a photo, when its thumbnails went ahead
PRIORITY_ML = 30  # embed, tag, faces
PRIORITY_TILES = 35  # deep-zoom tiles of a new upload: after everything people wait for
PRIORITY_BACKFILL = 90  # re-index after a version change, or a feature switched on
DEFAULT_PRIORITY = PRIORITY_DERIVED

DEFAULT_MAX_ATTEMPTS = 4  # the first run plus three retries
BACKOFF_BASE = timedelta(seconds=30)
BACKOFF_CAP = timedelta(hours=1)
ERROR_LIMIT = 4000  # characters of error text kept

STAGE_RE = re.compile(r"^[a-z][a-z0-9-]*$")

DEFER_DELAY = timedelta(seconds=10)

# Why a job could not run yet although nothing is wrong with it (``defer``, ``dead_reason``).
REASON_KEYS_NOT_READY = "keys_not_ready"
REASON_STORAGE_NOT_CONFIGURED = "storage_not_configured"
REASON_SCRATCH_BUSY = "scratch_busy"  # other jobs have claimed the scratch space for now
REASON_MODEL_UNAVAILABLE = "model_unavailable"  # smart search, faces: could not fetch the model

# The error text (``<exception class>: <message>``) that such failures recorded before the worker
# deferred them, when they used up the attempts and went dead. The messages are the ones
# ``keys.keyring`` and ``storage`` raise for "setup not finished", "checks not run", "the master
# key changed" and "no bucket connected yet".
SETUP_ERROR_PREFIXES: tuple[tuple[str, str], ...] = (
    ("KeyLifecycleError: Confirm the recovery kit", REASON_KEYS_NOT_READY),
    ("KeyLifecycleError: This instance has no master key yet", REASON_KEYS_NOT_READY),
    ("KeyLifecycleError: The key checks have not run yet", REASON_KEYS_NOT_READY),
    ("KeyLifecycleError: The master key changed", REASON_KEYS_NOT_READY),
    (
        "StorageConfigError: storage_provider=file is for tests and development only",
        REASON_STORAGE_NOT_CONFIGURED,
    ),
    ("StorageNotConfigured: ", REASON_STORAGE_NOT_CONFIGURED),
)


def utcnow() -> datetime:
    return datetime.now(UTC)


def backoff_delay(
    attempts: int, base: timedelta = BACKOFF_BASE, cap: timedelta = BACKOFF_CAP
) -> timedelta:
    """Delay before the next run after ``attempts`` claims: base, 2 x base, 4 x base ... capped."""
    seconds = base.total_seconds() * 2.0 ** min(max(attempts - 1, 0), 60)  # no overflow
    return min(timedelta(seconds=min(seconds, cap.total_seconds())), cap)


@dataclass(frozen=True)
class ClaimedJob:
    id: uuid.UUID
    library_id: uuid.UUID
    asset_id: uuid.UUID | None
    stage: str
    payload: dict[str, Any]
    priority: int
    attempts: int
    max_attempts: int
    version: str | None
    worker_id: str
    lease_expires_at: datetime


@dataclass(frozen=True)
class EnqueueResult:
    id: uuid.UUID
    status: str
    created: bool  # False when the (asset, stage) pair already had a job


@dataclass(frozen=True)
class Reclaimed:
    requeued: int
    dead: int


@dataclass(frozen=True)
class StaleResult:
    requeued: int
    created: int


@dataclass(frozen=True)
class DeadJob:
    id: uuid.UUID
    stage: str
    asset_id: uuid.UUID | None
    attempts: int
    error: str | None
    updated_at: datetime
    reason: str | None = None  # ``dead_reason``: set when the job died of the instance's setup


@dataclass(frozen=True)
class Outlook:
    soon: int  # queued jobs that are due, or will be within the time asked about
    running: int  # also those of a worker that is gone, until their lease is reclaimed


@dataclass(frozen=True)
class QueueStats:
    counts: dict[str, dict[str, int]]  # stage -> status -> count
    oldest_pending_seconds: dict[str, float]  # stage -> age of the oldest due queued job
    dead_total: int
    dead_recent: list[DeadJob]


def dead_reason(error: str | None) -> str | None:
    """``keys_not_ready`` or ``storage_not_configured`` when ``error`` is a setup failure
    (``SETUP_ERROR_PREFIXES``), else None."""
    if error:
        for prefix, reason in SETUP_ERROR_PREFIXES:
            if error.startswith(prefix):
                return reason
    return None


def _like_prefix(prefix: str) -> str:
    escaped = prefix.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return escaped + "%"


def _clip(error: str) -> str:
    return error if len(error) <= ERROR_LIMIT else error[: ERROR_LIMIT - 1] + "…"


def _rows(result: Any) -> int:
    return int(result.rowcount)


async def _notify(db: AsyncSession, stage: str) -> None:
    """Wakes the workers that listen, and starts one that sleeps (``jobs.wake``)."""
    request_wake()
    await db.execute(
        text("SELECT pg_notify(:channel, :stage)"),
        {"channel": NOTIFY_CHANNEL, "stage": stage},
    )


def _check_stage(stage: str) -> None:
    if not STAGE_RE.match(stage):
        raise ValueError(f"invalid stage name {stage!r}")


def _default_version(stage: str) -> str | None:
    from openphotos.jobs.registry import load_handlers  # local: it imports this module

    spec = load_handlers().get(stage)
    return spec.version if spec else None


def _default_attempts(stage: str) -> int:
    from openphotos.jobs.registry import load_handlers

    spec = load_handlers().get(stage)
    return spec.max_attempts if spec else DEFAULT_MAX_ATTEMPTS


# A finished job is re-queued when forced or when its recorded version differs from the new one.
_RESET = (
    "jobs.status IN ('succeeded', 'dead', 'cancelled') "
    "AND (:force OR jobs.model_version IS DISTINCT FROM EXCLUDED.model_version)"
)

_ENQUEUE = text(
    f"""
WITH put AS (
INSERT INTO jobs (id, library_id, asset_id, stage, status, priority, model_version, payload,
                  max_attempts, run_after, created_at, updated_at)
VALUES (:id, :library_id, :asset_id, :stage, 'queued', :priority, :version, :payload,
        :max_attempts, :run_after, :now, :now)
ON CONFLICT (asset_id, stage) WHERE asset_id IS NOT NULL DO UPDATE SET
    status = CASE WHEN {_RESET} THEN 'queued' ELSE jobs.status END,
    priority = CASE WHEN {_RESET} THEN EXCLUDED.priority
                    WHEN jobs.status = 'queued' THEN LEAST(jobs.priority, EXCLUDED.priority)
                    ELSE jobs.priority END,
    run_after = CASE WHEN {_RESET} THEN EXCLUDED.run_after
                     WHEN jobs.status = 'queued' THEN LEAST(jobs.run_after, EXCLUDED.run_after)
                     ELSE jobs.run_after END,
    payload = CASE WHEN {_RESET} THEN EXCLUDED.payload ELSE jobs.payload END,
    max_attempts = CASE WHEN {_RESET} THEN EXCLUDED.max_attempts ELSE jobs.max_attempts END,
    model_version = CASE WHEN {_RESET} THEN EXCLUDED.model_version ELSE jobs.model_version END,
    attempts = CASE WHEN {_RESET} THEN 0 ELSE jobs.attempts END,
    error = CASE WHEN {_RESET} THEN NULL ELSE jobs.error END,
    locked_by = CASE WHEN {_RESET} THEN NULL ELSE jobs.locked_by END,
    lease_expires_at = CASE WHEN {_RESET} THEN NULL ELSE jobs.lease_expires_at END,
    updated_at = :now
RETURNING id, status, (xmax = 0) AS created
)
SELECT id, status, created, pg_notify(:channel, :stage) FROM put
"""  # noqa: S608 - the f-string holds constants, no caller input
).bindparams(
    bindparam("id", type_=UUID(as_uuid=True)),
    bindparam("library_id", type_=UUID(as_uuid=True)),
    bindparam("asset_id", type_=UUID(as_uuid=True)),
    bindparam("payload", type_=JSONB),
)


async def enqueue(
    db: AsyncSession,
    *,
    library_id: uuid.UUID,
    stage: str,
    asset_id: uuid.UUID | None = None,
    payload: dict[str, Any] | None = None,
    priority: int = DEFAULT_PRIORITY,
    run_after: datetime | None = None,
    version: str | None = None,
    max_attempts: int | None = None,
    force: bool = False,
    now: datetime | None = None,
) -> EnqueueResult:
    """Queue ``stage`` for ``asset_id`` (or a library-wide job when ``asset_id`` is None).

    ``version`` is the handler version the job is meant for; it defaults to the registered
    handler's (``max_attempts`` likewise). Re-enqueueing a pair that has a live job (queued or
    running) changes nothing but may raise a queued job's priority and pull its ``run_after``
    earlier.
    """
    _check_stage(stage)
    moment = now or utcnow()
    row = (
        await db.execute(
            _ENQUEUE,
            {
                "id": uuid7(),
                "library_id": library_id,
                "asset_id": asset_id,
                "stage": stage,
                "priority": priority,
                "version": version if version is not None else _default_version(stage),
                "payload": payload or {},
                "max_attempts": max_attempts
                if max_attempts is not None
                else _default_attempts(stage),
                "run_after": run_after or moment,
                "now": moment,
                "force": force,
                "channel": NOTIFY_CHANNEL,
            },
        )
    ).one()
    # The statement has sent the NOTIFY. A job for later is no reason to start a sleeping worker.
    if run_after is None or run_after <= moment:
        request_wake()
    return EnqueueResult(id=row.id, status=row.status, created=bool(row.created))


_CLAIM = text(
    """
WITH picked AS (
    SELECT id FROM jobs
    WHERE status = 'queued' AND run_after <= :now
      AND (CAST(:stages AS text[]) IS NULL OR stage = ANY(CAST(:stages AS text[])))
    ORDER BY priority, run_after, id
    LIMIT :batch
    FOR UPDATE SKIP LOCKED
)
UPDATE jobs SET status = 'running', attempts = jobs.attempts + 1, locked_by = :worker,
                lease_expires_at = :lease_until, updated_at = :now
FROM picked WHERE jobs.id = picked.id
RETURNING jobs.id, jobs.library_id, jobs.asset_id, jobs.stage, jobs.payload, jobs.priority,
          jobs.attempts, jobs.max_attempts, jobs.model_version, jobs.run_after
"""
).bindparams(bindparam("stages", type_=ARRAY(Text)))


async def claim(
    db: AsyncSession,
    *,
    worker_id: str,
    batch: int = 1,
    lease: timedelta = timedelta(minutes=10),
    stages: Sequence[str] | None = None,
    now: datetime | None = None,
) -> list[ClaimedJob]:
    """Atomically take up to ``batch`` due jobs. Commit right after, to publish the lease."""
    if batch < 1:
        return []
    moment = now or utcnow()
    lease_until = moment + lease
    rows = (
        await db.execute(
            _CLAIM,
            {
                "now": moment,
                "stages": list(stages) if stages is not None else None,
                "batch": batch,
                "worker": worker_id,
                "lease_until": lease_until,
            },
        )
    ).all()
    rows = sorted(rows, key=lambda r: (r.priority, r.run_after, r.id))
    return [_claimed(r, worker_id, lease_until) for r in rows]


def _claimed(row: Any, worker_id: str, lease_until: datetime) -> ClaimedJob:
    return ClaimedJob(
        id=row.id,
        library_id=row.library_id,
        asset_id=row.asset_id,
        stage=row.stage,
        payload=row.payload or {},
        priority=row.priority,
        attempts=row.attempts,
        max_attempts=row.max_attempts,
        version=row.model_version,
        worker_id=worker_id,
        lease_expires_at=lease_until,
    )


@dataclass(frozen=True)
class Wanted:
    """What a worker could start of one stage now."""

    stage: str
    free: int  # at most this many
    lease: timedelta
    idle: bool = False  # it runs none of this stage
    decodes: bool = False  # these stages share ``decode_free`` places
    quiet: bool = False  # these share ``quiet_free``, and start only if nothing ``ahead`` waits


_CLAIM_DUE = text(
    """
WITH wanted AS (
    SELECT * FROM unnest(:stages, :free, :leases, :idle, :decodes, :quiet)
        AS w(stage, free, lease, idle, decodes, quiet)
    WHERE NOT w.quiet OR NOT EXISTS (
        SELECT 1 FROM jobs a
        WHERE a.status = 'queued' AND a.run_after <= :now AND a.stage = ANY(:ahead)
    )
), due AS (
    SELECT c.*, w.lease, w.idle, w.decodes, w.quiet,
           row_number() OVER (PARTITION BY w.stage
                              ORDER BY c.priority, c.run_after, c.id) AS in_stage,
           row_number() OVER (PARTITION BY w.decodes
                              ORDER BY c.priority, c.run_after, c.id) AS in_group
    FROM wanted w CROSS JOIN LATERAL (
        SELECT j.id, j.priority, j.run_after FROM jobs j
        WHERE j.status = 'queued' AND j.run_after <= :now AND j.stage = w.stage
        ORDER BY j.priority, j.run_after, j.id
        LIMIT w.free
        FOR UPDATE SKIP LOCKED
    ) c
), picked AS MATERIALIZED (
    SELECT id, lease FROM (
        SELECT id, lease, quiet, row_number() OVER (
            PARTITION BY quiet
            ORDER BY (idle AND in_stage = 1 AND NOT decodes AND NOT quiet) DESC,
                     priority, run_after, id) AS place
        FROM due WHERE NOT decodes OR in_group <= :decode_free
    ) d WHERE place <= CASE WHEN quiet THEN :quiet_free ELSE :batch END
)
UPDATE jobs SET status = 'running', attempts = jobs.attempts + 1, locked_by = :worker,
                lease_expires_at = :now + make_interval(secs => picked.lease), updated_at = :now
FROM picked WHERE jobs.id = picked.id
RETURNING jobs.id, jobs.library_id, jobs.asset_id, jobs.stage, jobs.payload, jobs.priority,
          jobs.attempts, jobs.max_attempts, jobs.model_version, jobs.run_after,
          jobs.lease_expires_at
"""
).bindparams(
    bindparam("stages", type_=ARRAY(Text)),
    bindparam("free", type_=ARRAY(Integer)),
    bindparam("leases", type_=ARRAY(Double)),
    bindparam("idle", type_=ARRAY(Boolean)),
    bindparam("decodes", type_=ARRAY(Boolean)),
    bindparam("quiet", type_=ARRAY(Boolean)),
    bindparam("ahead", type_=ARRAY(Text)),
    bindparam("now", type_=DateTime(timezone=True)),
)


async def claim_due(
    db: AsyncSession,
    *,
    worker_id: str,
    wanted: Iterable[Wanted],
    batch: int,
    decode_free: int,
    quiet_free: int = 1,
    ahead: Collection[str] = (),
    now: datetime | None = None,
) -> list[ClaimedJob]:
    """Atomically take up to ``batch`` due jobs of several stages, the most urgent first, and
    ``quiet_free`` of the quiet ones besides.

    * A stage that is ``idle`` gets its first job before anything else, so a long backlog of one
      stage never keeps another from running at all.
    * The stages that decode pictures or video share ``decode_free`` places, strictly by priority:
      deep-zoom tiles are taken only when fewer thumbnails wait than there are places.
    * Of the ``quiet`` stages together at most ``quiet_free`` jobs are taken, and none while a due
      job of a stage in ``ahead`` waits.

    Commit right after, to publish the leases (or run it in an autocommit session).
    """
    rows = [w for w in wanted if w.free > 0]
    if not rows:
        return []
    found = (
        await db.execute(
            _CLAIM_DUE,
            {
                "stages": [w.stage for w in rows],
                "free": [w.free for w in rows],
                "leases": [w.lease.total_seconds() for w in rows],
                "idle": [w.idle for w in rows],
                "decodes": [w.decodes for w in rows],
                "quiet": [w.quiet for w in rows],
                "ahead": sorted(ahead),
                "decode_free": decode_free,
                "quiet_free": quiet_free,
                "batch": max(0, batch),
                "worker": worker_id,
                "now": now or utcnow(),
            },
        )
    ).all()
    return [
        _claimed(r, worker_id, r.lease_expires_at)
        for r in sorted(found, key=lambda r: (r.priority, r.run_after, r.id))
    ]


async def heartbeat(
    db: AsyncSession,
    job_id: uuid.UUID,
    worker_id: str,
    *,
    lease: timedelta = timedelta(minutes=10),
    now: datetime | None = None,
) -> bool:
    """Extend the lease. False means the job is no longer this worker's: stop working on it."""
    moment = now or utcnow()
    result = await db.execute(
        text(
            "UPDATE jobs SET lease_expires_at = :until, updated_at = :now "
            "WHERE id = :id AND locked_by = :worker AND status = 'running'"
        ),
        {"id": job_id, "worker": worker_id, "until": moment + lease, "now": moment},
    )
    return _rows(result) > 0


async def complete(
    db: AsyncSession,
    job_id: uuid.UUID,
    worker_id: str,
    *,
    version: str | None = None,
    now: datetime | None = None,
) -> bool:
    """Mark a running job succeeded and record the handler ``version`` that produced it."""
    result = await db.execute(
        text(
            "UPDATE jobs SET status = 'succeeded', error = NULL, locked_by = NULL, "
            "lease_expires_at = NULL, model_version = COALESCE(:version, model_version), "
            "payload = payload - 'invite_token' - 'reset_token', "
            "updated_at = :now WHERE id = :id AND locked_by = :worker AND status = 'running'"
        ),
        {"id": job_id, "worker": worker_id, "version": version, "now": now or utcnow()},
    )
    return _rows(result) > 0


async def fail(
    db: AsyncSession,
    job_id: uuid.UUID,
    worker_id: str,
    error: str,
    *,
    retryable: bool = True,
    backoff_base: timedelta = BACKOFF_BASE,
    backoff_cap: timedelta = BACKOFF_CAP,
    now: datetime | None = None,
) -> str | None:
    """Record a failure. Returns the new status (``queued`` for a retry, ``dead``), or None
    when the worker no longer holds the job."""
    row = (
        await db.execute(
            text(
                """
UPDATE jobs SET
    status = CASE WHEN :retryable AND attempts < max_attempts THEN 'queued' ELSE 'dead' END,
    run_after = CASE WHEN :retryable AND attempts < max_attempts
                     THEN :now + make_interval(
                         secs => LEAST(:base * power(2, GREATEST(attempts - 1, 0)), :cap))
                     ELSE run_after END,
    payload = CASE WHEN :retryable AND attempts < max_attempts THEN payload
                   ELSE payload - 'invite_token' - 'reset_token' END,
    error = :error, locked_by = NULL, lease_expires_at = NULL, updated_at = :now
WHERE id = :id AND locked_by = :worker AND status = 'running'
RETURNING status
"""
            ),
            {
                "id": job_id,
                "worker": worker_id,
                "error": _clip(error),
                "retryable": retryable,
                "base": backoff_base.total_seconds(),
                "cap": backoff_cap.total_seconds(),
                "now": now or utcnow(),
            },
        )
    ).first()
    return row.status if row else None


async def defer(
    db: AsyncSession,
    job_id: uuid.UUID,
    worker_id: str,
    reason: str,
    error: str,
    *,
    delay: timedelta = DEFER_DELAY,
    now: datetime | None = None,
) -> bool:
    """Put a running job back for a failure that is the instance's, not the job's: queued again
    after ``delay``, the attempt refunded, never dead. ``reason`` (``REASON_*``) and ``error`` are
    recorded in ``error`` so the admin list says why the job waits. False when the worker no
    longer holds the job."""
    moment = now or utcnow()
    row = (
        await db.execute(
            text(
                "UPDATE jobs SET status = 'queued', attempts = GREATEST(attempts - 1, 0), "
                "run_after = :run_after, error = :error, locked_by = NULL, "
                "lease_expires_at = NULL, updated_at = :now "
                "WHERE id = :id AND locked_by = :worker AND status = 'running' RETURNING id"
            ),
            {
                "id": job_id,
                "worker": worker_id,
                "run_after": moment + delay,
                "error": _clip(f"waiting ({reason}): {error}"),
                "now": moment,
            },
        )
    ).first()
    return row is not None


async def revive_setup_dead(
    db: AsyncSession, *, reason: str | None = None, now: datetime | None = None
) -> int:
    """Re-queue, with a fresh attempt budget, the dead jobs that died of the instance's setup
    (``dead_reason``; only ``reason``'s if given). Returns how many."""
    patterns = [
        _like_prefix(prefix)
        for prefix, why in SETUP_ERROR_PREFIXES
        if reason is None or why == reason
    ]
    rows = (
        await db.execute(
            text(
                "UPDATE jobs SET status = 'queued', attempts = 0, run_after = :now, "
                "locked_by = NULL, lease_expires_at = NULL, updated_at = :now "
                "WHERE status = 'dead' AND error LIKE ANY(CAST(:patterns AS text[])) "
                "RETURNING stage"
            ).bindparams(bindparam("patterns", type_=ARRAY(Text))),
            {"patterns": patterns, "now": now or utcnow()},
        )
    ).all()
    for stage in {r.stage for r in rows}:
        await _notify(db, stage)
    return len(rows)


async def release(
    db: AsyncSession, job_id: uuid.UUID, worker_id: str, *, now: datetime | None = None
) -> bool:
    """Hand a running job back untouched (graceful shutdown): queued again, attempt refunded."""
    row = (
        await db.execute(
            text(
                "UPDATE jobs SET status = 'queued', attempts = GREATEST(attempts - 1, 0), "
                "locked_by = NULL, lease_expires_at = NULL, updated_at = :now "
                "WHERE id = :id AND locked_by = :worker AND status = 'running' RETURNING stage"
            ),
            {"id": job_id, "worker": worker_id, "now": now or utcnow()},
        )
    ).first()
    if row:
        await _notify(db, row.stage)
    return row is not None


async def reclaim_expired(db: AsyncSession, *, now: datetime | None = None) -> Reclaimed:
    """Return ``running`` jobs whose lease expired to ``queued``; ``dead`` if out of attempts."""
    rows = (
        await db.execute(
            text(
                """
UPDATE jobs SET
    status = CASE WHEN attempts >= max_attempts THEN 'dead' ELSE 'queued' END,
    payload = CASE WHEN attempts < max_attempts THEN payload
                   ELSE payload - 'invite_token' - 'reset_token' END,
    error = 'lease expired: the worker (' || COALESCE(locked_by, '?') || ') stopped responding',
    locked_by = NULL, lease_expires_at = NULL, updated_at = :now
WHERE id IN (
    SELECT id FROM jobs WHERE status = 'running' AND lease_expires_at < :now
    FOR UPDATE SKIP LOCKED
)
RETURNING status, stage
"""
            ),
            {"now": now or utcnow()},
        )
    ).all()
    for stage in {r.stage for r in rows if r.status == "queued"}:
        await _notify(db, stage)
    return Reclaimed(
        requeued=sum(r.status == "queued" for r in rows),
        dead=sum(r.status == "dead" for r in rows),
    )


async def cancel(
    db: AsyncSession,
    job_id: uuid.UUID,
    *,
    worker_id: str | None = None,
    now: datetime | None = None,
) -> bool:
    """Cancel a queued or running job. A running handler learns at its next heartbeat.
    ``worker_id``: only if that worker holds it."""
    result = await db.execute(
        text(
            "UPDATE jobs SET status = 'cancelled', locked_by = NULL, lease_expires_at = NULL, "
            "payload = payload - 'invite_token' - 'reset_token', "
            "updated_at = :now WHERE id = :id AND status IN ('queued', 'running') "
            "AND (CAST(:worker AS text) IS NULL OR locked_by = :worker)"
        ),
        {"id": job_id, "worker": worker_id, "now": now or utcnow()},
    )
    return _rows(result) > 0


async def cancel_for_asset(
    db: AsyncSession,
    asset_id: uuid.UUID,
    *,
    stages: Sequence[str] | None = None,
    now: datetime | None = None,
) -> int:
    """Cancel every live job of an asset, optionally only some stages."""
    result = await db.execute(
        text(
            "UPDATE jobs SET status = 'cancelled', locked_by = NULL, lease_expires_at = NULL, "
            "updated_at = :now WHERE asset_id = :asset AND status IN ('queued', 'running') "
            "AND (CAST(:stages AS text[]) IS NULL OR stage = ANY(CAST(:stages AS text[])))"
        ).bindparams(bindparam("stages", type_=ARRAY(Text))),
        {
            "asset": asset_id,
            "stages": list(stages) if stages is not None else None,
            "now": now or utcnow(),
        },
    )
    return _rows(result)


async def retry(db: AsyncSession, job_id: uuid.UUID, *, now: datetime | None = None) -> bool:
    """Put a dead or cancelled job back in the queue with a fresh attempt budget."""
    row = (
        await db.execute(
            text(
                "UPDATE jobs SET status = 'queued', attempts = 0, run_after = :now, "
                "locked_by = NULL, lease_expires_at = NULL, updated_at = :now "
                "WHERE id = :id AND status IN ('dead', 'cancelled') RETURNING stage"
            ),
            {"id": job_id, "now": now or utcnow()},
        )
    ).first()
    if row:
        await _notify(db, row.stage)
    return row is not None


async def rearm(db: AsyncSession, job_id: uuid.UUID, *, now: datetime | None = None) -> bool:
    """Queue a finished (succeeded, dead or cancelled) job again, as for a recurring stage."""
    row = (
        await db.execute(
            text(
                "UPDATE jobs SET status = 'queued', attempts = 0, error = NULL, run_after = :now, "
                "locked_by = NULL, lease_expires_at = NULL, updated_at = :now "
                "WHERE id = :id AND status IN ('succeeded', 'dead', 'cancelled') RETURNING stage"
            ),
            {"id": job_id, "now": now or utcnow()},
        )
    ).first()
    if row:
        await _notify(db, row.stage)
    return row is not None


async def retry_dead(
    db: AsyncSession, *, stage: str | None = None, now: datetime | None = None
) -> int:
    """Retry all: re-queue every dead job (of one stage, if given)."""
    rows = (
        await db.execute(
            text(
                "UPDATE jobs SET status = 'queued', attempts = 0, run_after = :now, "
                "locked_by = NULL, lease_expires_at = NULL, updated_at = :now "
                "WHERE status = 'dead' AND (CAST(:stage AS text) IS NULL OR stage = :stage) "
                "RETURNING stage"
            ),
            {"stage": stage, "now": now or utcnow()},
        )
    ).all()
    for s in {r.stage for r in rows}:
        await _notify(db, s)
    return len(rows)


async def rerun_stale(
    db: AsyncSession,
    *,
    stage: str,
    version: str | None = None,
    priority: int = PRIORITY_BACKFILL,
    include_missing: bool = False,
    library_id: uuid.UUID | None = None,
    now: datetime | None = None,
) -> StaleResult:
    """Re-run ``stage`` wherever it last ran under another version (a model or handler upgrade).

    Succeeded and dead jobs recorded under a different ``version`` go back to ``queued`` at
    ``priority`` (backfill by default, behind fresh uploads). Cancelled jobs stay cancelled and
    live ones finish first (call again afterwards). ``include_missing`` also creates the job for
    every non-trashed asset that has none, for "turn a feature on" backfills. ``version``
    defaults to the registered handler's.
    """
    _check_stage(stage)
    if version is None:
        version = _default_version(stage)
    params: dict[str, Any] = {
        "stage": stage,
        "version": version,
        "priority": priority,
        "now": now or utcnow(),
        "library": library_id,
    }
    lib = bindparam("library", type_=UUID(as_uuid=True))
    requeued = _rows(
        await db.execute(
            text(
                "UPDATE jobs SET status = 'queued', attempts = 0, error = NULL, "
                "model_version = :version, priority = :priority, run_after = :now, "
                "locked_by = NULL, lease_expires_at = NULL, updated_at = :now "
                "WHERE stage = :stage AND status IN ('succeeded', 'dead') "
                "AND model_version IS DISTINCT FROM :version "
                "AND (CAST(:library AS uuid) IS NULL OR library_id = :library)"
            ).bindparams(lib),
            params,
        )
    )
    created = 0
    if include_missing:
        created = _rows(
            await db.execute(
                text(
                    "INSERT INTO jobs (id, library_id, asset_id, stage, status, priority, "
                    "model_version, run_after, created_at, updated_at) "
                    "SELECT gen_random_uuid(), a.library_id, a.id, :stage, 'queued', :priority, "
                    ":version, :now, :now, :now FROM assets a WHERE a.trashed_at IS NULL "
                    "AND (CAST(:library AS uuid) IS NULL OR a.library_id = :library) "
                    "ON CONFLICT (asset_id, stage) WHERE asset_id IS NOT NULL DO NOTHING"
                ).bindparams(lib),
                params,
            )
        )
    if requeued or created:
        await _notify(db, stage)
    return StaleResult(requeued=requeued, created=created)


async def outlook(
    db: AsyncSession,
    *,
    within: timedelta = timedelta(0),
    stages: Sequence[str] | None = None,
    now: datetime | None = None,
) -> Outlook:
    """Whether there is anything to stay awake for: jobs due by ``now + within`` and jobs that are
    running, of these ``stages`` (default all)."""
    row = (
        await db.execute(
            text(
                "SELECT count(*) FILTER (WHERE status = 'queued') AS soon, "
                "count(*) FILTER (WHERE status = 'running') AS running FROM jobs "
                "WHERE (status = 'running' OR (status = 'queued' AND run_after <= :until)) "
                "AND (CAST(:stages AS text[]) IS NULL OR stage = ANY(CAST(:stages AS text[])))"
            ).bindparams(bindparam("stages", type_=ARRAY(Text))),
            {
                "until": (now or utcnow()) + within,
                "stages": list(stages) if stages is not None else None,
            },
        )
    ).one()
    return Outlook(soon=row.soon, running=row.running)


async def stats(
    db: AsyncSession, *, now: datetime | None = None, dead_limit: int = 50
) -> QueueStats:
    moment = now or utcnow()
    counts: dict[str, dict[str, int]] = {}
    for r in await db.execute(
        text("SELECT stage, status, count(*) AS n FROM jobs GROUP BY stage, status")
    ):
        counts.setdefault(r.stage, {})[r.status] = r.n
    oldest = {
        r.stage: max((moment - r.oldest).total_seconds(), 0.0)
        for r in await db.execute(
            text(
                "SELECT stage, min(run_after) AS oldest FROM jobs "
                "WHERE status = 'queued' AND run_after <= :now GROUP BY stage"
            ),
            {"now": moment},
        )
    }
    dead = [
        DeadJob(r.id, r.stage, r.asset_id, r.attempts, r.error, r.updated_at, dead_reason(r.error))
        for r in await db.execute(
            text(
                "SELECT id, stage, asset_id, attempts, error, updated_at FROM jobs "
                "WHERE status = 'dead' ORDER BY updated_at DESC LIMIT :n"
            ),
            {"n": dead_limit},
        )
    ]
    total = sum(c.get("dead", 0) for c in counts.values())
    return QueueStats(counts, oldest, total, dead)
