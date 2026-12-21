"""``/api/admin/jobs``: owner-only queue statistics and dead-letter retry (OP-022).

These need Postgres (see conftest); they skip locally without one and run in CI.
"""

import uuid
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from fastapi import FastAPI
from sessionkit import Seeder, cookie
from sqlalchemy import select

from openphotos.auth.csrf import CSRF_HEADER
from openphotos.db.models import Library
from openphotos.jobs import queue

pytestmark = pytest.mark.anyio


class As:
    """Requests with one user's session cookie (and the CSRF header on writes)."""

    def __init__(self, api: httpx.AsyncClient, value: str | None) -> None:
        self.api = api
        self.headers = cookie(value) if value else {}

    async def get(self, path: str) -> httpx.Response:
        return await self.api.get(path, headers=self.headers)

    async def post(self, path: str) -> httpx.Response:
        return await self.api.post(path, headers={CSRF_HEADER: "1", **self.headers})


def error_code(response: httpx.Response) -> str:
    return response.json()["detail"]["code"]


@pytest.fixture
def owner(api: httpx.AsyncClient, seed: Seeder) -> As:
    return As(api, seed.session(seed.user("owner", library=True)))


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


async def test_stats_are_owner_only(api: httpx.AsyncClient, owner: As, seed: Seeder) -> None:
    anonymous = As(api, None)
    assert (await anonymous.get("/api/admin/jobs/stats")).status_code == 401

    member = As(api, seed.session(seed.user("member")))
    denied = await member.get("/api/admin/jobs/stats")
    assert denied.status_code == 403 and error_code(denied) == "forbidden"

    admin = As(api, seed.session(seed.user("admin")))
    assert (await admin.get("/api/admin/jobs/stats")).status_code == 403

    assert (await owner.get("/api/admin/jobs/stats")).status_code == 200


async def test_stats_report_counts_age_and_dead_letters(app: FastAPI, owner: As) -> None:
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
    assert body["deadJobs"][0]["reason"] is None  # the job's own failure
    assert body["oldestPendingSeconds"] == by_stage["noop"]["oldestPendingSeconds"]


async def test_a_job_killed_by_unfinished_setup_says_so(app: FastAPI, owner: As) -> None:
    async with app.state.sessionmaker() as db:
        library_id = (await db.scalars(select(Library.id))).one()
        job = await queue.enqueue(db, library_id=library_id, stage="selftest", max_attempts=1)
        await db.commit()
        await queue.claim(db, worker_id="w", stages=["selftest"])
        error = "KeyLifecycleError: Confirm the recovery kit to finish setup first."
        await queue.fail(db, job.id, "w", error)
        await db.commit()
    dead = (await owner.get("/api/admin/jobs/stats")).json()["deadJobs"]
    assert [(d["id"], d["reason"]) for d in dead] == [(str(job.id), "keys_not_ready")]


async def test_retry_requeues_a_dead_job(app: FastAPI, owner: As) -> None:
    ids = await _seed(app)
    response = await owner.post(f"/api/admin/jobs/{ids['dead']}/retry")
    assert response.status_code == 200
    assert response.json() == {"id": str(ids["dead"]), "status": "queued"}
    stats = (await owner.get("/api/admin/jobs/stats")).json()
    assert stats["deadTotal"] == 0 and stats["totals"]["queued"] == 3


async def test_retry_rejects_live_and_unknown_jobs(app: FastAPI, owner: As) -> None:
    ids = await _seed(app)
    live = await owner.post(f"/api/admin/jobs/{ids['old']}/retry")
    assert live.status_code == 409 and error_code(live) == "job_not_retryable"
    missing = await owner.post(f"/api/admin/jobs/{uuid.uuid4()}/retry")
    assert missing.status_code == 404 and error_code(missing) == "job_not_found"


async def test_retry_is_owner_only(
    app: FastAPI, api: httpx.AsyncClient, owner: As, seed: Seeder
) -> None:
    ids = await _seed(app)
    member = As(api, seed.session(seed.user("member")))
    denied = await member.post(f"/api/admin/jobs/{ids['dead']}/retry")
    assert denied.status_code == 403
    anonymous = As(api, None)
    assert (await anonymous.post(f"/api/admin/jobs/{ids['dead']}/retry")).status_code == 401
