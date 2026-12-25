"""Queue semantics against Postgres: claim, leases, retries, dedupe, versions, stats."""

import asyncio
import uuid
from datetime import timedelta
from typing import Any

import pytest
from jobkit import SM, T0, AssetFactory, call, claim, enqueue, row
from sqlalchemy import text

from openphotos.jobs import queue

pytestmark = pytest.mark.anyio


# --- enqueue and dedupe -----------------------------------------------------------------------


async def test_enqueue_dedupes_on_asset_and_stage(
    sessionmaker: SM, library_id: uuid.UUID, new_asset: AssetFactory
) -> None:
    asset = await new_asset()
    first = await enqueue(sessionmaker, library_id, stage="noop", asset_id=asset, now=T0)
    again = await enqueue(sessionmaker, library_id, stage="noop", asset_id=asset, now=T0)
    other = await enqueue(sessionmaker, library_id, stage="selftest", asset_id=asset, now=T0)
    assert first.created and not again.created and other.created
    assert again.id == first.id != other.id
    async with sessionmaker() as db:
        count = (await db.execute(text("SELECT count(*) FROM jobs"))).scalar_one()
    assert count == 2


async def test_jobs_without_an_asset_are_not_deduplicated(
    sessionmaker: SM, library_id: uuid.UUID
) -> None:
    a = await enqueue(sessionmaker, library_id, stage="noop")
    b = await enqueue(sessionmaker, library_id, stage="noop")
    assert a.id != b.id and a.created and b.created


async def test_reenqueue_raises_priority_of_a_queued_job_only(
    sessionmaker: SM, library_id: uuid.UUID, new_asset: AssetFactory
) -> None:
    asset = await new_asset()
    job = await enqueue(sessionmaker, library_id, stage="noop", asset_id=asset, priority=90, now=T0)
    await enqueue(sessionmaker, library_id, stage="noop", asset_id=asset, priority=10, now=T0)
    assert (await row(sessionmaker, job.id))["priority"] == 10
    (claimed,) = await claim(sessionmaker, now=T0)
    await enqueue(sessionmaker, library_id, stage="noop", asset_id=asset, priority=0, now=T0)
    current = await row(sessionmaker, job.id)
    assert current["priority"] == 10 and current["status"] == "running" and claimed.attempts == 1


async def test_finished_job_requeues_only_with_force_or_a_new_version(
    sessionmaker: SM, library_id: uuid.UUID, new_asset: AssetFactory
) -> None:
    asset = await new_asset()
    job = await enqueue(sessionmaker, library_id, stage="noop", asset_id=asset, version="1", now=T0)
    await claim(sessionmaker, now=T0)
    await call(sessionmaker, queue.complete, job.id, "w1", version="1", now=T0)

    same = await enqueue(
        sessionmaker, library_id, stage="noop", asset_id=asset, version="1", now=T0
    )
    assert same.status == "succeeded"

    forced = await enqueue(
        sessionmaker, library_id, stage="noop", asset_id=asset, version="1", force=True, now=T0
    )
    assert forced.status == "queued" and not forced.created
    assert (await row(sessionmaker, job.id))["attempts"] == 0

    await claim(sessionmaker, now=T0)
    await call(sessionmaker, queue.complete, job.id, "w1", version="1", now=T0)
    newer = await enqueue(
        sessionmaker, library_id, stage="noop", asset_id=asset, version="2", now=T0
    )
    assert newer.status == "queued"
    assert (await row(sessionmaker, job.id))["model_version"] == "2"


async def test_enqueue_defaults_come_from_the_registry(
    sessionmaker: SM, library_id: uuid.UUID
) -> None:
    job = await enqueue(sessionmaker, library_id, stage="noop")
    current = await row(sessionmaker, job.id)
    assert current["model_version"] == "1"
    assert current["max_attempts"] == queue.DEFAULT_MAX_ATTEMPTS


# --- claim ------------------------------------------------------------------------------------


async def test_claim_orders_by_priority_and_respects_run_after(
    sessionmaker: SM, library_id: uuid.UUID
) -> None:
    low = await enqueue(sessionmaker, library_id, stage="noop", priority=90, now=T0)
    high = await enqueue(sessionmaker, library_id, stage="noop", priority=10, now=T0)
    later = await enqueue(
        sessionmaker,
        library_id,
        stage="noop",
        priority=0,
        run_after=T0 + timedelta(minutes=5),
        now=T0,
    )
    got = await claim(sessionmaker, batch=10, now=T0)
    assert [j.id for j in got] == [high.id, low.id]
    assert all(j.attempts == 1 and j.worker_id == "w1" for j in got)
    assert await claim(sessionmaker, batch=10, now=T0 + timedelta(minutes=1)) == []
    (due,) = await claim(sessionmaker, "w2", batch=10, now=T0 + timedelta(minutes=5))
    assert due.id == later.id


async def test_claim_filters_by_stage(sessionmaker: SM, library_id: uuid.UUID) -> None:
    await enqueue(sessionmaker, library_id, stage="noop", now=T0)
    selftest = await enqueue(sessionmaker, library_id, stage="selftest", now=T0)
    got = await claim(sessionmaker, stages=["selftest"], batch=5, now=T0)
    assert [j.id for j in got] == [selftest.id]
    assert await claim(sessionmaker, stages=[], batch=5, now=T0) == []


async def test_concurrent_claimers_never_double_claim(
    sessionmaker: SM, library_id: uuid.UUID
) -> None:
    total, claimers = 240, 8
    async with sessionmaker() as db:
        for _ in range(total):
            await queue.enqueue(db, library_id=library_id, stage="noop", now=T0)
        await db.commit()

    async def drain(name: str) -> list[uuid.UUID]:
        mine: list[uuid.UUID] = []
        while True:
            got = await claim(sessionmaker, name, batch=7, now=T0)
            if not got:
                return mine
            mine.extend(j.id for j in got)
            await asyncio.sleep(0)

    results = await asyncio.gather(*(drain(f"w{i}") for i in range(claimers)))
    everything = [job_id for ids in results for job_id in ids]
    assert len(everything) == total
    assert len(set(everything)) == total  # nobody got a job twice
    async with sessionmaker() as db:
        rows = (await db.execute(text("SELECT DISTINCT attempts, status FROM jobs"))).all()
    assert [(r.attempts, r.status) for r in rows] == [(1, "running")]


async def test_a_claim_skips_rows_locked_by_another_transaction(
    sessionmaker: SM, library_id: uuid.UUID
) -> None:
    first = await enqueue(sessionmaker, library_id, stage="noop", priority=1, now=T0)
    second = await enqueue(sessionmaker, library_id, stage="noop", priority=2, now=T0)
    async with sessionmaker() as holder:
        await holder.execute(
            text("SELECT id FROM jobs WHERE id = :id FOR UPDATE"), {"id": first.id}
        )
        got = await claim(sessionmaker, "w2", batch=5, now=T0)  # does not wait for the lock
        assert [j.id for j in got] == [second.id]
        await holder.rollback()


# --- leases -----------------------------------------------------------------------------------


async def test_expired_lease_is_reclaimed_and_the_old_worker_is_fenced_out(
    sessionmaker: SM, library_id: uuid.UUID
) -> None:
    job = await enqueue(sessionmaker, library_id, stage="noop", now=T0)
    await claim(sessionmaker, "dead-worker", lease=timedelta(seconds=60), now=T0)

    early = await call(sessionmaker, queue.reclaim_expired, now=T0 + timedelta(seconds=30))
    assert early == queue.Reclaimed(0, 0)

    late = await call(sessionmaker, queue.reclaim_expired, now=T0 + timedelta(seconds=61))
    assert late == queue.Reclaimed(1, 0)
    current = await row(sessionmaker, job.id)
    assert current["status"] == "queued" and current["locked_by"] is None
    assert "lease expired" in str(current["error"])

    (again,) = await claim(sessionmaker, "w2", now=T0 + timedelta(seconds=62))
    assert again.id == job.id and again.attempts == 2
    # The first worker wakes up and tries to report: nothing changes.
    assert not await call(sessionmaker, queue.complete, job.id, "dead-worker")
    assert await call(sessionmaker, queue.fail, job.id, "dead-worker", "x") is None
    assert not await call(sessionmaker, queue.heartbeat, job.id, "dead-worker")
    assert (await row(sessionmaker, job.id))["status"] == "running"


async def test_heartbeat_extends_the_lease(sessionmaker: SM, library_id: uuid.UUID) -> None:
    job = await enqueue(sessionmaker, library_id, stage="noop", now=T0)
    lease = timedelta(seconds=60)
    await claim(sessionmaker, lease=lease, now=T0)
    beat_at = T0 + timedelta(seconds=50)
    assert await call(sessionmaker, queue.heartbeat, job.id, "w1", lease=lease, now=beat_at)
    still = await call(sessionmaker, queue.reclaim_expired, now=T0 + timedelta(seconds=61))
    assert still == queue.Reclaimed(0, 0)
    gone = await call(sessionmaker, queue.reclaim_expired, now=T0 + timedelta(seconds=111))
    assert gone == queue.Reclaimed(1, 0)


async def test_reclaim_dead_letters_a_job_that_keeps_killing_workers(
    sessionmaker: SM, library_id: uuid.UUID
) -> None:
    job = await enqueue(sessionmaker, library_id, stage="noop", max_attempts=2, now=T0)
    now = T0
    for _ in range(2):
        await claim(sessionmaker, lease=timedelta(seconds=10), now=now)
        now += timedelta(seconds=11)
        await call(sessionmaker, queue.reclaim_expired, now=now)
    assert (await row(sessionmaker, job.id))["status"] == "dead"


# --- failure, backoff, dead letter ------------------------------------------------------------


async def test_failures_back_off_exponentially_then_dead_letter(
    sessionmaker: SM, library_id: uuid.UUID
) -> None:
    job = await enqueue(sessionmaker, library_id, stage="noop", max_attempts=4, now=T0)
    now = T0
    for attempt, delay in enumerate([30, 60, 120], start=1):
        (claimed,) = await claim(sessionmaker, now=now)
        assert claimed.attempts == attempt
        status = await call(sessionmaker, queue.fail, job.id, "w1", f"boom {attempt}", now=now)
        assert status == "queued"
        current = await row(sessionmaker, job.id)
        assert current["run_after"] == now + timedelta(seconds=delay)
        assert current["error"] == f"boom {attempt}"
        # Not claimable a second before the backoff ends; claimable when it does.
        assert await claim(sessionmaker, now=now + timedelta(seconds=delay - 1)) == []
        now += timedelta(seconds=delay)
    (last,) = await claim(sessionmaker, now=now)
    assert last.attempts == 4
    assert await call(sessionmaker, queue.fail, job.id, "w1", "final", now=now) == "dead"
    current = await row(sessionmaker, job.id)
    assert current["status"] == "dead" and current["error"] == "final"
    assert await claim(sessionmaker, now=now + timedelta(days=1)) == []


async def test_backoff_is_capped(sessionmaker: SM, library_id: uuid.UUID) -> None:
    job = await enqueue(sessionmaker, library_id, stage="noop", max_attempts=50, now=T0)
    async with sessionmaker() as db:
        await db.execute(text("UPDATE jobs SET attempts = 20"))
        await db.commit()
    await claim(sessionmaker, now=T0)  # attempt 21
    await call(sessionmaker, queue.fail, job.id, "w1", "x", now=T0)
    assert (await row(sessionmaker, job.id))["run_after"] == T0 + queue.BACKOFF_CAP


async def test_permanent_failure_goes_straight_to_dead(
    sessionmaker: SM, library_id: uuid.UUID
) -> None:
    job = await enqueue(sessionmaker, library_id, stage="noop", now=T0)
    await claim(sessionmaker, now=T0)
    status = await call(sessionmaker, queue.fail, job.id, "w1", "corrupt", retryable=False, now=T0)
    assert status == "dead"


async def test_release_refunds_the_attempt(sessionmaker: SM, library_id: uuid.UUID) -> None:
    job = await enqueue(sessionmaker, library_id, stage="noop", now=T0)
    await claim(sessionmaker, now=T0)
    assert await call(sessionmaker, queue.release, job.id, "w1", now=T0)
    current = await row(sessionmaker, job.id)
    assert (current["status"], current["attempts"], current["locked_by"]) == ("queued", 0, None)


# --- cancel and retry -------------------------------------------------------------------------


async def test_cancel_and_retry(
    sessionmaker: SM, library_id: uuid.UUID, new_asset: AssetFactory
) -> None:
    asset = await new_asset()
    job = await enqueue(sessionmaker, library_id, stage="noop", asset_id=asset, now=T0)
    other = await enqueue(sessionmaker, library_id, stage="selftest", asset_id=asset, now=T0)
    await claim(sessionmaker, stages=["noop"], now=T0)
    assert await call(sessionmaker, queue.cancel, job.id, now=T0)
    assert not await call(sessionmaker, queue.heartbeat, job.id, "w1", now=T0)  # told to stop
    assert not await call(sessionmaker, queue.complete, job.id, "w1", now=T0)
    assert not await call(sessionmaker, queue.cancel, job.id)  # already cancelled

    assert await call(sessionmaker, queue.cancel_for_asset, asset, now=T0) == 1  # the other one
    assert (await row(sessionmaker, other.id))["status"] == "cancelled"

    assert await call(sessionmaker, queue.retry, job.id, now=T0)
    assert (await row(sessionmaker, job.id))["status"] == "queued"
    assert not await call(sessionmaker, queue.retry, job.id)  # queued jobs are not retryable


async def test_retry_dead_requeues_everything_dead(sessionmaker: SM, library_id: uuid.UUID) -> None:
    ids = [
        (await enqueue(sessionmaker, library_id, stage="noop", max_attempts=1, now=T0)).id
        for _ in range(3)
    ]
    for _ in ids:
        await claim(sessionmaker, now=T0)
    for job_id in ids:
        await call(sessionmaker, queue.fail, job_id, "w1", "x", now=T0)
    assert await call(sessionmaker, queue.retry_dead, stage="selftest") == 0
    assert await call(sessionmaker, queue.retry_dead, stage="noop", now=T0) == 3
    assert len(await claim(sessionmaker, batch=10, now=T0)) == 3


# --- versions ---------------------------------------------------------------------------------


async def test_rerun_stale_requeues_only_other_versions(
    sessionmaker: SM, library_id: uuid.UUID, new_asset: AssetFactory
) -> None:
    ids = []
    for _ in range(3):
        asset = await new_asset()
        job = await enqueue(
            sessionmaker, library_id, stage="noop", asset_id=asset, version="1", now=T0
        )
        ids.append(job.id)
    await claim(sessionmaker, batch=3, now=T0)
    await call(sessionmaker, queue.complete, ids[0], "w1", version="1", now=T0)
    # The second is cancelled and the third still running: neither reruns.
    await call(sessionmaker, queue.cancel, ids[1], now=T0)

    result = await call(sessionmaker, queue.rerun_stale, stage="noop", version="2", now=T0)
    assert result == queue.StaleResult(requeued=1, created=0)
    rows = [await row(sessionmaker, i) for i in ids]
    assert [r["status"] for r in rows] == ["queued", "cancelled", "running"]
    assert rows[0]["model_version"] == "2" and rows[0]["priority"] == queue.PRIORITY_BACKFILL
    # Idempotent: nothing is stale any more.
    again = await call(sessionmaker, queue.rerun_stale, stage="noop", version="2", now=T0)
    assert again == queue.StaleResult(0, 0)


async def test_rerun_stale_regenerates_thumbnails_made_under_the_old_version_at_low_priority(
    sessionmaker: SM, library_id: uuid.UUID, new_asset: AssetFactory
) -> None:
    """The sized thumbnail set bumped DERIVE_VERSION: a library made under version 2 is requeued
    by ``rerun_stale(stage="thumb")``, behind fresh uploads, and a second call finds nothing."""
    from openphotos.media.derive import DERIVE_VERSION

    old_version = "2:t256:p2048:q80"
    assert old_version != DERIVE_VERSION
    ids = []
    for _ in range(2):
        asset = await new_asset()
        job = await enqueue(
            sessionmaker, library_id, stage="thumb", asset_id=asset, version=old_version, now=T0
        )
        ids.append(job.id)
    await claim(sessionmaker, stages=["thumb"], batch=2, now=T0)
    for job_id in ids:
        await call(sessionmaker, queue.complete, job_id, "w1", version=old_version, now=T0)
    fresh = await new_asset()
    upload = await enqueue(
        sessionmaker,
        library_id,
        stage="thumb",
        asset_id=fresh,
        priority=queue.PRIORITY_FRESH,
        now=T0,
    )

    result = await call(sessionmaker, queue.rerun_stale, stage="thumb", now=T0)
    assert result == queue.StaleResult(requeued=2, created=0)
    for job_id in ids:
        job = await row(sessionmaker, job_id)
        assert job["status"] == "queued" and job["model_version"] == DERIVE_VERSION
        assert job["priority"] == queue.PRIORITY_BACKFILL
    claimed = await claim(sessionmaker, stages=["thumb"], batch=3, now=T0)
    assert claimed[0].id == upload.id  # a new upload is made before the backfill
    assert await call(sessionmaker, queue.rerun_stale, stage="thumb", now=T0) == (
        queue.StaleResult(0, 0)
    )


async def test_rerun_stale_can_backfill_missing_assets(
    sessionmaker: SM, library_id: uuid.UUID, new_asset: AssetFactory
) -> None:
    have, missing = await new_asset(), await new_asset()
    await enqueue(sessionmaker, library_id, stage="noop", asset_id=have, version="1", now=T0)
    result = await call(
        sessionmaker, queue.rerun_stale, stage="noop", version="1", include_missing=True, now=T0
    )
    assert result == queue.StaleResult(requeued=0, created=1)
    async with sessionmaker() as db:
        got = (await db.execute(text("SELECT asset_id FROM jobs WHERE stage = 'noop'"))).scalars()
        assert set(got) == {have, missing}


# --- stats ------------------------------------------------------------------------------------


async def test_stats_counts_ages_and_dead_letters(sessionmaker: SM, library_id: uuid.UUID) -> None:
    await enqueue(sessionmaker, library_id, stage="noop", now=T0)
    await enqueue(sessionmaker, library_id, stage="noop", now=T0 + timedelta(seconds=40))
    await enqueue(sessionmaker, library_id, stage="noop", run_after=T0 + timedelta(days=1), now=T0)
    dead = await enqueue(sessionmaker, library_id, stage="selftest", max_attempts=1, now=T0)
    await claim(sessionmaker, stages=["selftest"], now=T0)
    await call(sessionmaker, queue.fail, dead.id, "w1", "bad input", now=T0)

    snapshot = await call(sessionmaker, queue.stats, now=T0 + timedelta(seconds=100))
    assert snapshot.counts == {"noop": {"queued": 3}, "selftest": {"dead": 1}}
    assert snapshot.oldest_pending_seconds == {"noop": 100.0}  # the future job is not pending yet
    assert snapshot.dead_total == 1
    assert [(d.id, d.error) for d in snapshot.dead_recent] == [(dead.id, "bad input")]


# --- claim_due: one statement for every stage of a worker ---------------------------------------


async def claim_due(
    sm: SM,
    *wanted: queue.Wanted,
    batch: int = 20,
    decode_free: int = 20,
    ahead: tuple[str, ...] = (),
    quiet_free: int = 1,
) -> list[queue.ClaimedJob]:
    return await call(
        sm,
        queue.claim_due,
        worker_id="w1",
        wanted=wanted,
        batch=batch,
        decode_free=decode_free,
        ahead=ahead,
        quiet_free=quiet_free,
        now=T0,
    )


def wanted(stage: str, free: int = 5, **kwargs: Any) -> queue.Wanted:
    return queue.Wanted(stage, free, timedelta(minutes=5), **kwargs)


async def test_claim_due_keeps_to_each_stages_limit_and_lease(
    sessionmaker: SM, library_id: uuid.UUID
) -> None:
    for _ in range(3):
        for stage in ("noop", "selftest", "place"):
            await enqueue(sessionmaker, library_id, stage=stage, now=T0)
    later = await enqueue(
        sessionmaker, library_id, stage="noop", priority=0, run_after=T0 + timedelta(1), now=T0
    )
    jobs = await claim_due(
        sessionmaker,
        queue.Wanted("noop", 2, timedelta(minutes=5)),
        queue.Wanted("selftest", 5, timedelta(minutes=30)),
        queue.Wanted("place", 0, timedelta(minutes=5)),
    )
    assert sorted(j.stage for j in jobs) == ["noop"] * 2 + ["selftest"] * 3
    assert later.id not in {j.id for j in jobs}
    for job in jobs:
        current = await row(sessionmaker, job.id)
        assert current["status"] == "running" and current["locked_by"] == "w1"
        assert current["attempts"] == job.attempts == 1
        lease = timedelta(minutes=5 if job.stage == "noop" else 30)
        assert current["lease_expires_at"] == job.lease_expires_at == T0 + lease
    # What was claimed is not claimed again.
    again = await claim_due(sessionmaker, wanted("noop"), wanted("selftest"))
    assert [j.stage for j in again] == ["noop"]


async def test_claim_due_takes_the_most_urgent_first_but_starves_no_idle_stage(
    sessionmaker: SM, library_id: uuid.UUID
) -> None:
    for _ in range(6):
        await enqueue(sessionmaker, library_id, stage="noop", priority=10, now=T0)
    await enqueue(sessionmaker, library_id, stage="selftest", priority=90, now=T0)
    busy = await claim_due(sessionmaker, wanted("noop"), wanted("selftest"), batch=2)
    assert [j.stage for j in busy] == ["noop", "noop"]
    idle = await claim_due(sessionmaker, wanted("noop"), wanted("selftest", idle=True), batch=2)
    assert [j.stage for j in idle] == ["noop", "selftest"]


async def test_claim_due_takes_tiles_only_when_no_thumbnail_wants_the_place(
    sessionmaker: SM, library_id: uuid.UUID
) -> None:
    for _ in range(4):
        for stage, priority in (
            ("tiles", queue.PRIORITY_TILES),
            ("thumb", queue.PRIORITY_FRESH),
        ):
            await enqueue(sessionmaker, library_id, stage=stage, priority=priority, now=T0)
    # Being idle gives a decoding stage no precedence.
    both = [wanted("thumb", decodes=True), wanted("tiles", 1, decodes=True, idle=True)]
    first = await claim_due(sessionmaker, *both, decode_free=3)
    assert [j.stage for j in first] == ["thumb"] * 3
    second = await claim_due(sessionmaker, *both, decode_free=3)
    assert [j.stage for j in second] == ["thumb", "tiles"]
    assert await claim_due(sessionmaker, *both, decode_free=0) == []


async def test_claim_due_from_several_workers_never_shares_a_job(
    sessionmaker: SM, library_id: uuid.UUID
) -> None:
    for _ in range(30):
        await enqueue(sessionmaker, library_id, stage="noop", now=T0)
        await enqueue(sessionmaker, library_id, stage="selftest", now=T0)
    claims = await asyncio.gather(
        *(claim_due(sessionmaker, wanted("noop", 10), wanted("selftest", 10)) for _ in range(8))
    )
    ids = [job.id for jobs in claims for job in jobs]
    assert len(ids) == len(set(ids)) and len(ids) >= 20


async def test_claim_due_takes_few_quiet_jobs_and_only_when_nobody_waits(
    sessionmaker: SM, library_id: uuid.UUID
) -> None:
    for _ in range(3):
        for stage in ("embed", "faces"):
            await enqueue(sessionmaker, library_id, stage=stage, priority=30, now=T0)
    quiet = [wanted(s, 1, quiet=True, idle=True) for s in ("embed", "faces")]
    upload = await enqueue(sessionmaker, library_id, stage="thumb", priority=10, now=T0)
    # Also when this worker has no place for the thumbnail.
    assert await claim_due(sessionmaker, *quiet, ahead=("thumb",)) == []
    jobs = await claim_due(sessionmaker, *quiet, wanted("thumb"), ahead=("thumb",))
    assert [j.id for j in jobs] == [upload.id]
    # It runs now and nothing waits. One for later does not count.
    later = T0 + timedelta(minutes=1)
    await enqueue(sessionmaker, library_id, stage="thumb", run_after=later, now=T0)
    assert len(await claim_due(sessionmaker, *quiet, ahead=("thumb",))) == 1
    # They have places of their own, and of both stages together no more than those.
    quiet = [wanted(s, 5, quiet=True, idle=True) for s in ("embed", "faces")]
    taken = await claim_due(sessionmaker, *quiet, batch=0, quiet_free=3, ahead=("thumb",))
    assert len(taken) == 3
    assert await claim_due(sessionmaker, *quiet, quiet_free=0) == []
    assert len(await claim_due(sessionmaker, *quiet, quiet_free=9)) == 2
