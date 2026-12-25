"""The decoder slots and the memory budget that a worker's jobs share (no database)."""

import asyncio
import os
from datetime import timedelta
from typing import Any, cast

import pytest

from openphotos.jobs import limits as limits_module
from openphotos.jobs.limits import (
    QUIET_PAUSE,
    Buffers,
    Decoders,
    Limits,
    Moment,
    Quiet,
    jobs_at_once,
    long_slots,
)
from openphotos.jobs.queue import PRIORITY_FRESH, PRIORITY_TILES, ClaimedJob
from openphotos.jobs.registry import JobContext

pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


class Crowd:
    """Jobs that each hold a slot (or some bytes) until they are told to let go."""

    def __init__(self) -> None:
        self.running: list[str] = []
        self.started: list[str] = []
        self._tasks: dict[str, asyncio.Task[None]] = {}
        self._go: dict[str, asyncio.Event] = {}

    async def add(self, name: str, holding: Any) -> None:
        self._go[name] = asyncio.Event()

        async def hold() -> None:
            async with holding:
                self.running.append(name)
                self.started.append(name)
                try:
                    await self._go[name].wait()
                finally:
                    self.running.remove(name)

        self._tasks[name] = asyncio.create_task(hold())
        await self.settle()

    async def finish(self, name: str) -> None:
        self._go[name].set()
        await self._tasks[name]
        await self.settle()

    async def cancel(self, name: str) -> None:
        self._tasks[name].cancel()
        await asyncio.gather(self._tasks[name], return_exceptions=True)
        await self.settle()

    @staticmethod
    async def settle() -> None:
        for _ in range(5):
            await asyncio.sleep(0)


def test_sizes() -> None:
    assert [jobs_at_once(n) for n in (1, 2, 3, 4, 40)] == [8, 16, 24, 24, 40]
    assert [long_slots(n) for n in (1, 2, 3)] == [1, 1, 2]


async def test_the_most_urgent_waiter_gets_the_next_slot() -> None:
    decoders, crowd = Decoders(1), Crowd()
    await crowd.add("first", decoders.slot(10))
    await crowd.add("tiles", decoders.slot(35))
    await crowd.add("late", decoders.slot(90))
    await crowd.add("fresh-1", decoders.slot(10))
    await crowd.add("fresh-2", decoders.slot(10))
    assert crowd.running == ["first"] and decoders.waiting(10) == 2  # not the less urgent ones
    for name in ("first", "fresh-1", "fresh-2", "tiles", "late"):
        await crowd.finish(name)
    assert crowd.started == ["first", "fresh-1", "fresh-2", "tiles", "late"]


async def test_transcodes_leave_a_slot_for_photos() -> None:
    decoders, crowd = Decoders(2), Crowd()
    await crowd.add("video", decoders.slot(22, long=True))
    await crowd.add("video-2", decoders.slot(22, long=True))
    assert crowd.running == ["video"] and not decoders.blocked  # one slot stays free
    await crowd.add("tiles", decoders.slot(35))  # short: it may use that slot
    await crowd.add("tiles-2", decoders.slot(35))
    await crowd.add("photo", decoders.slot(10))
    assert crowd.running == ["video", "tiles"]
    await crowd.finish("tiles")
    assert crowd.running == ["video", "photo"]  # and a photo goes before the next one
    await crowd.finish("photo")
    await crowd.finish("tiles-2")
    assert crowd.running == ["video"]
    await crowd.finish("video")
    assert crowd.running == ["video-2"]
    await crowd.finish("video-2")


async def test_with_one_slot_a_transcode_blocks_and_says_so() -> None:
    decoders, crowd = Decoders(1), Crowd()
    await crowd.add("video", decoders.slot(22, long=True))
    assert decoders.blocked
    await crowd.finish("video")
    assert not decoders.blocked


async def test_a_cancelled_waiter_or_holder_gives_its_slot_back() -> None:
    decoders, crowd = Decoders(1), Crowd()
    await crowd.add("holder", decoders.slot(10))
    await crowd.add("waiter", decoders.slot(10))
    await crowd.add("next", decoders.slot(10))
    await crowd.cancel("waiter")
    assert decoders.waiting(10) == 1
    await crowd.cancel("holder")
    assert crowd.running == ["next"]
    await crowd.finish("next")
    await crowd.add("after", decoders.slot(10))
    assert crowd.running == ["after"]
    await crowd.finish("after")


async def test_a_slot_granted_to_a_job_that_is_being_cancelled_is_not_lost() -> None:
    decoders, crowd = Decoders(1), Crowd()
    await crowd.add("holder", decoders.slot(10))
    await crowd.add("waiter", decoders.slot(10))
    crowd._go["holder"].set()
    await crowd._tasks["holder"]  # the slot is granted; "waiter" has not run yet
    await crowd.cancel("waiter")
    await crowd.add("next", decoders.slot(10))
    assert crowd.running == ["next"]
    await crowd.finish("next")


async def test_originals_in_memory_stay_within_the_budget() -> None:
    buffers, crowd = Buffers(100), Crowd()
    await crowd.add("a", buffers.hold(60))
    await crowd.add("b", buffers.hold(40))
    await crowd.add("huge", buffers.hold(5000))  # more than there is: alone
    await crowd.add("small", buffers.hold(1))  # does not overtake it for ever
    assert crowd.running == ["a", "b"]
    await crowd.finish("a")
    assert crowd.running == ["b"]
    await crowd.finish("b")
    assert crowd.running == ["huge"]
    await crowd.finish("huge")
    assert crowd.running == ["small"]
    await crowd.finish("small")


async def test_a_cancelled_hold_returns_its_bytes() -> None:
    buffers, crowd = Buffers(10), Crowd()
    await crowd.add("a", buffers.hold(10))
    await crowd.add("b", buffers.hold(10))
    await crowd.add("c", buffers.hold(10))
    await crowd.cancel("b")
    await crowd.cancel("a")
    assert crowd.running == ["c"]
    await crowd.finish("c")


def _context(limits: Limits, priority: int = PRIORITY_FRESH) -> JobContext:
    job = cast(ClaimedJob, type("Job", (), {"priority": priority})())
    nothing = cast(Any, None)
    return JobContext(
        job=job,
        session=nothing,
        settings=nothing,
        keyring=nothing,
        log=nothing,
        _store=nothing,
        limits=limits,
    )


async def test_waiting_for_a_turn_does_not_count_towards_the_timeout() -> None:
    limits, crowd = Limits(Decoders(1)), Crowd()
    await crowd.add("holder", limits.decoders.slot(10))
    ctx = _context(limits, PRIORITY_TILES)

    async def job() -> str:
        async with asyncio.timeout(0.2) as ctx.deadline, ctx.buffer(5), ctx.decoder():
            return "decoded"

    task = asyncio.create_task(job())
    await asyncio.sleep(0.5)
    assert not task.done()  # well past its timeout, and still waiting
    await crowd.finish("holder")
    assert await task == "decoded"

    async def slow() -> None:
        async with asyncio.timeout(0.05) as ctx.deadline, ctx.decoder():
            await asyncio.sleep(timedelta(minutes=1).total_seconds())

    with pytest.raises(TimeoutError):  # the clock runs again once it has the slot
        await slow()
    assert not limits.decoders.blocked and limits.decoders.waiting(99) == 0


async def test_a_second_counts_once_however_many_quiet_jobs_wait() -> None:
    now: list[Moment] = [(0.0, 0.0)]
    quiet = Quiet(lambda: now[0])

    def at(seconds: float, cpu: float) -> Moment:
        now[0] = (seconds, cpu)
        return now[0]

    first, second = at(0, 0), at(1, 0)
    at(6, 2)
    assert quiet.took(first) == (6, 2)
    at(8, 3)
    assert quiet.took(second) == (2, 1)
    third = at(9, 3)  # the second between two jobs counts too
    at(12, 5)
    assert quiet.took(third) == (4, 2)
    fourth = at(12 + QUIET_PAUSE, 50)  # but not a break, and what others did in it
    at(15 + QUIET_PAUSE, 51)
    assert quiet.took(fourth) == (3, 1)
    fifth = at(16 + QUIET_PAUSE, 51)
    at(17 + QUIET_PAUSE, 100_000)  # somebody's transcode has ended
    seconds, cpu = quiet.took(fifth)
    assert (seconds, cpu) == (2, 2 * (os.cpu_count() or 1))


async def test_quiet_jobs_give_way_and_do_not_count_the_wait(monkeypatch: Any) -> None:
    monkeypatch.setattr(limits_module, "QUIET_LOOKS_AGAIN", 0.01)
    now: list[Moment] = [(0.0, 0.0)]
    quiet, busy, ran = Quiet(lambda: now[0]), [True], list[int]()
    quiet.busy = lambda: busy[0]

    async def job(n: int) -> None:
        async with quiet.turn():
            ran.append(n)

    tasks = [asyncio.create_task(job(n)) for n in range(2)]
    await asyncio.sleep(0.1)
    assert ran == []
    now[0], busy[0] = (600.0, 900.0), False
    await asyncio.gather(*tasks)
    assert ran == [0, 1]
    now[0] = (602.0, 901.0)
    assert quiet.took((0.0, 0.0)) == (2, 1)
