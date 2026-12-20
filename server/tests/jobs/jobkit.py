"""Helpers shared by the job queue tests."""

import asyncio
import uuid
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from openphotos.jobs import queue

T0 = datetime(2030, 1, 1, tzinfo=UTC)

SM = async_sessionmaker[AsyncSession]
AssetFactory = Callable[[], Awaitable[uuid.UUID]]


async def row(sm: SM, job_id: uuid.UUID) -> dict[str, Any]:
    async with sm() as db:
        result = await db.execute(text("SELECT * FROM jobs WHERE id = :id"), {"id": job_id})
        return dict(result.one()._mapping)


async def enqueue(sm: SM, library_id: uuid.UUID, **kwargs: Any) -> queue.EnqueueResult:
    async with sm() as db:
        result = await queue.enqueue(db, library_id=library_id, **kwargs)
        await db.commit()
        return result


async def claim(sm: SM, worker: str = "w1", **kwargs: Any) -> list[queue.ClaimedJob]:
    async with sm() as db:
        jobs = await queue.claim(db, worker_id=worker, **kwargs)
        await db.commit()
        return jobs


async def call(sm: SM, fn: Callable[..., Awaitable[Any]], *args: Any, **kwargs: Any) -> Any:
    """Run one queue function in its own committed transaction."""
    async with sm() as db:
        result = await fn(db, *args, **kwargs)
        await db.commit()
        return result


async def wait_until(
    predicate: Callable[[], Awaitable[bool]], seconds: float = 10.0, interval: float = 0.02
) -> None:
    deadline = asyncio.get_running_loop().time() + seconds
    while not await predicate():
        if asyncio.get_running_loop().time() > deadline:
            raise AssertionError("condition not reached in time")
        await asyncio.sleep(interval)


def status_is(sm: SM, job_id: uuid.UUID, *statuses: str) -> Callable[[], Awaitable[bool]]:
    async def check() -> bool:
        return (await row(sm, job_id))["status"] in statuses

    return check
