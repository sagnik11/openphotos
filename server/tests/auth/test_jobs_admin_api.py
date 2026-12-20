"""``/api/admin/jobs``: owner-only queue statistics and dead-letter retry (OP-022).

These need Postgres (see conftest); they skip locally without one and run in CI.
"""

import uuid
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from authkit import ClientFactory, error_code, join, setup_owner
from fastapi import FastAPI
from sqlalchemy import select

from openphotos.db.models import Library
from openphotos.jobs import queue

pytestmark = pytest.mark.anyio


@pytest.fixture
async def owner(clients: ClientFactory) -> httpx.AsyncClient:
    client = clients()
    await setup_owner(client)
    return client


async def _seed(app: FastAPI) -> dict[str, uuid.UUID]:
    """Two noop jobs (one old and due, one future), one dead selftest job."""
    now = datetime.now(UTC)
    async with app.state.sessionmaker() as db:
        library_id = (await db.scalars(select(Library.id))).one()
        old = await queue.enqueue(
            db, library_id=library_id, stage="noop", now=now - timedelta(seconds=90)
        )
        await queue.enqueue(
            db, library_id=library_id, stage="noop", run_after=now + timedelta(days=1), now=now
        )
        dead = await queue.enqueue(db, library_id=library_id, stage="selftest", max_attempts=1)
        await db.commit()
        await queue.claim(db, worker_id="w", stages=["selftest"])
        await queue.fail(db, dead.id, "w", "bad input")
        await db.commit()
    return {"old": old.id, "dead": dead.id}


async def test_stats_are_owner_only(
    app: FastAPI, owner: httpx.AsyncClient, clients: ClientFactory
) -> None:
    anonymous = clients()
    assert (await anonymous.get("/api/admin/jobs/stats")).status_code == 401

    member = clients()
    await join(owner, member)
    denied = await member.get("/api/admin/jobs/stats")
    assert denied.status_code == 403 and error_code(denied) == "forbidden"

    admin = clients()
    await join(owner, admin, role="admin", email="ada@example.test")
    assert (await admin.get("/api/admin/jobs/stats")).status_code == 403

    assert (await owner.get("/api/admin/jobs/stats")).status_code == 200


async def test_stats_report_counts_age_and_dead_letters(
    app: FastAPI, owner: httpx.AsyncClient
) -> None:
    ids = await _seed(app)
    body = (await owner.get("/api/admin/jobs/stats")).json()
    by_stage = {s["stage"]: s for s in body["stages"]}
    assert by_stage["noop"]["queued"] == 2 and by_stage["noop"]["dead"] == 0
    assert 85 < by_stage["noop"]["oldestPendingSeconds"] < 600
    assert by_stage["selftest"]["dead"] == 1
    assert by_stage["selftest"]["oldestPendingSeconds"] is None
    assert body["totals"]["queued"] == 2 and body["totals"]["dead"] == 1
    assert body["deadTotal"] == 1
    assert body["deadJobs"][0]["id"] == str(ids["dead"])
    assert body["deadJobs"][0]["error"] == "bad input"
    assert body["oldestPendingSeconds"] == by_stage["noop"]["oldestPendingSeconds"]


async def test_retry_requeues_a_dead_job(app: FastAPI, owner: httpx.AsyncClient) -> None:
    ids = await _seed(app)
    response = await owner.post(f"/api/admin/jobs/{ids['dead']}/retry")
    assert response.status_code == 200
    assert response.json() == {"id": str(ids["dead"]), "status": "queued"}
    stats = (await owner.get("/api/admin/jobs/stats")).json()
    assert stats["deadTotal"] == 0 and stats["totals"]["queued"] == 3


async def test_retry_rejects_live_and_unknown_jobs(app: FastAPI, owner: httpx.AsyncClient) -> None:
    ids = await _seed(app)
    live = await owner.post(f"/api/admin/jobs/{ids['old']}/retry")
    assert live.status_code == 409 and error_code(live) == "job_not_retryable"
    missing = await owner.post(f"/api/admin/jobs/{uuid.uuid4()}/retry")
    assert missing.status_code == 404 and error_code(missing) == "job_not_found"


async def test_retry_is_owner_only(
    app: FastAPI, owner: httpx.AsyncClient, clients: ClientFactory
) -> None:
    ids = await _seed(app)
    member = clients()
    await join(owner, member)
    denied = await member.post(f"/api/admin/jobs/{ids['dead']}/retry")
    assert denied.status_code == 403
    assert (await clients().post(f"/api/admin/jobs/{ids['dead']}/retry")).status_code in (401, 403)
