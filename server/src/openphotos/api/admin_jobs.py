"""``/api/admin/jobs``: queue statistics and dead-letter retry (OP-022). Owner only.

Depends on the auth layer only through ``require_role`` (see ``openphotos.auth.deps``).
"""

import uuid
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends
from sqlalchemy import text

from openphotos.api.errors import api_error, error_responses
from openphotos.api.schemas import ApiModel
from openphotos.auth.deps import Db, Principal, require_role
from openphotos.jobs import queue
from openphotos.jobs.queue import DeadJob

router = APIRouter(prefix="/admin/jobs", tags=["jobs"], responses=error_responses(401, 403))

Owner = Annotated[Principal, Depends(require_role("owner"))]

STATUSES = ("queued", "running", "succeeded", "dead", "cancelled")


class StageStats(ApiModel):
    stage: str
    queued: int
    running: int
    succeeded: int
    dead: int
    cancelled: int
    oldest_pending_seconds: float | None  # age of the oldest queued job that is due


class DeadJobInfo(ApiModel):
    id: uuid.UUID
    stage: str
    asset_id: uuid.UUID | None
    attempts: int
    error: str | None
    updated_at: datetime
    # ``keys_not_ready`` or ``storage_not_configured`` when the job died because setup was not
    # finished (before the worker put such jobs back instead); the worker queues those again
    # by itself once the keys are ready. Null for a failure of the job itself.
    reason: str | None = None


class JobStats(ApiModel):
    stages: list[StageStats]
    totals: dict[str, int]
    oldest_pending_seconds: float | None
    dead_total: int
    dead_jobs: list[DeadJobInfo]  # the most recent dead letters


class RetryResult(ApiModel):
    id: uuid.UUID
    status: str


def _dead(job: DeadJob) -> DeadJobInfo:
    return DeadJobInfo(
        id=job.id,
        stage=job.stage,
        asset_id=job.asset_id,
        attempts=job.attempts,
        error=job.error,
        updated_at=job.updated_at,
        reason=job.reason,
    )


@router.get("/stats", response_model=JobStats)
async def job_stats(_owner: Owner, db: Db) -> JobStats:
    snapshot = await queue.stats(db)
    stages = [
        StageStats(
            stage=stage,
            oldest_pending_seconds=snapshot.oldest_pending_seconds.get(stage),
            **{status: counts.get(status, 0) for status in STATUSES},
        )
        for stage, counts in sorted(snapshot.counts.items())
    ]
    totals = {s: sum(c.get(s, 0) for c in snapshot.counts.values()) for s in STATUSES}
    ages = list(snapshot.oldest_pending_seconds.values())
    return JobStats(
        stages=stages,
        totals=totals,
        oldest_pending_seconds=max(ages) if ages else None,
        dead_total=snapshot.dead_total,
        dead_jobs=[_dead(j) for j in snapshot.dead_recent],
    )


@router.post("/{job_id}/retry", response_model=RetryResult, responses=error_responses(404, 409))
async def retry_job(job_id: uuid.UUID, _owner: Owner, db: Db) -> RetryResult:
    """Queue a dead or cancelled job again with a fresh attempt budget."""
    status = (
        await db.execute(text("SELECT status FROM jobs WHERE id = :id"), {"id": job_id})
    ).scalar_one_or_none()
    if status is None:
        raise api_error(404, "job_not_found", "No such job.")
    if not await queue.retry(db, job_id):
        raise api_error(409, "job_not_retryable", f"A {status} job cannot be retried.")
    await db.commit()
    return RetryResult(id=job_id, status="queued")
