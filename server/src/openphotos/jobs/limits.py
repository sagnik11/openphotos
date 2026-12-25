"""What jobs share inside one worker: the decoder slots, and the memory for originals.

Most of a photo's processing is waiting: for the database, for the bucket. The worker therefore runs
many more jobs at once than it has cores (``jobs_at_once``), and only the parts that need a core and
a lot of memory take turns:

* ``Decoders``: ``OPENPHOTOS_WORKER_MAX_CONCURRENCY`` slots for decoder children and ffmpeg. A
  large RAW or TIFF needs up to about 3 GiB in its child, so this is also what bounds the memory.
  The most urgent waiter (lowest priority number) goes first, then the one that waited longest.
  Transcodes (``long``) leave one slot free when there is more than one: they can take hours, and
  new photos should not stay without a thumbnail for that time.
* ``Buffers``: how many bytes of decrypted originals the jobs may hold together, waiting for a slot
  or decoding. Forty phone photos fit; an original that is larger than the whole budget is handled
  alone.

* ``Quiet``: for smart search and people. Up to ``QUIET_AT_ONCE`` of their jobs run at the same
  time, but only one of them computes (a decoder child, ffmpeg, a model): the others fetch the next
  pictures and write the last results meanwhile. It lets nobody in while an upload is processed.

A job that needs a slot and bytes takes the buffer first and holds it while it waits for the slot.
The other order would let two jobs wait for each other.
"""

import asyncio
import contextlib
import heapq
import itertools
import os
import time
from collections import deque
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field

JOBS_PER_SLOT = 8  # enough to keep a core busy with the database 250 ms away (measured)
MAX_JOBS = 24
DEFAULT_BUFFER_BYTES = 256 * 1024 * 1024
# Looking at a photo is one to two seconds of computing, and four to six of waiting for a database
# and a bucket 250 ms away. Those who wait hold a preview each, a few megabytes together.
QUIET_AT_ONCE = 6
QUIET_PAUSE = 10.0  # seconds without a quiet job: longer, and it was no work but a break
QUIET_LOOKS_AGAIN = 0.2


def jobs_at_once(slots: int) -> int:
    """How many jobs a worker with ``slots`` decoder slots runs at the same time, waiting ones
    included."""
    return max(slots, min(slots * JOBS_PER_SLOT, MAX_JOBS))


def long_slots(slots: int) -> int:
    return max(1, slots - 1)


@dataclass(order=True)
class _Waiter:
    priority: int
    order: int
    long: bool = field(compare=False)
    granted: asyncio.Future[None] = field(compare=False)


class Decoders:
    def __init__(self, slots: int = 1) -> None:
        self.slots = slots
        self._busy = 0
        self._long = 0
        self._waiting: list[_Waiter] = []
        self._order = itertools.count()

    def waiting(self, priority: int) -> int:
        """How many jobs at least as urgent as ``priority`` wait for a slot."""
        return sum(w.priority <= priority and not w.granted.done() for w in self._waiting)

    @property
    def blocked(self) -> bool:
        """A transcode holds the only slot: nothing else that decodes can start for a while."""
        return self._long >= self.slots

    @contextlib.asynccontextmanager
    async def slot(self, priority: int, *, long: bool = False) -> AsyncIterator[None]:
        waiter = _Waiter(
            priority, next(self._order), long, asyncio.get_running_loop().create_future()
        )
        heapq.heappush(self._waiting, waiter)
        self._grant()
        try:
            await waiter.granted
        except asyncio.CancelledError:
            if waiter.granted.done() and not waiter.granted.cancelled():
                self._release(long)  # granted and cancelled at the same moment
            else:
                waiter.granted.cancel()
                self._grant()
            raise
        try:
            yield
        finally:
            self._release(long)

    def _release(self, long: bool) -> None:
        self._busy -= 1
        self._long -= long
        self._grant()

    def _grant(self) -> None:
        held_back = []
        while self._waiting and self._busy < self.slots:
            waiter = heapq.heappop(self._waiting)
            if waiter.granted.done():  # cancelled while it waited
                continue
            if waiter.long and self._long >= long_slots(self.slots):
                held_back.append(waiter)
                continue
            self._busy += 1
            self._long += waiter.long
            waiter.granted.set_result(None)
        for waiter in held_back:
            heapq.heappush(self._waiting, waiter)


class Buffers:
    """A budget of bytes, handed out in the order it was asked for."""

    def __init__(self, total: int = DEFAULT_BUFFER_BYTES) -> None:
        self.total = total
        self._free = total
        self._waiting: deque[tuple[int, asyncio.Future[None]]] = deque()

    @contextlib.asynccontextmanager
    async def hold(self, size: int) -> AsyncIterator[None]:
        size = min(max(size, 0), self.total)
        granted: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        self._waiting.append((size, granted))
        self._grant()
        try:
            await granted
        except asyncio.CancelledError:
            if granted.done() and not granted.cancelled():
                self._free += size
            else:
                granted.cancel()
            self._grant()
            raise
        try:
            yield
        finally:
            self._free += size
            self._grant()

    def _grant(self) -> None:
        while self._waiting:
            size, granted = self._waiting[0]
            if not granted.done():
                if size > self._free:
                    return
                self._free -= size
                granted.set_result(None)
            self._waiting.popleft()


Moment = tuple[float, float]  # seconds, processor seconds


def _moment() -> Moment:
    """With the processor time of the children that have ended: the decoder is one."""
    used = os.times()
    return time.monotonic(), used.user + used.system + used.children_user + used.children_system


class Quiet:
    """The turns of the quiet jobs, and what a photo takes when several are under way."""

    def __init__(self, now: Callable[[], Moment] = _moment) -> None:
        self.busy: Callable[[], bool] = lambda: False  # work that goes first is running
        self.now = now
        self._turn = asyncio.Lock()
        self._last: Moment | None = None  # the end of the last job, or of a wait for ``busy``

    @contextlib.asynccontextmanager
    async def turn(self) -> AsyncIterator[None]:
        async with self._turn:
            if self.busy():
                while self.busy():  # noqa: ASYNC110 - the worker has no event for it
                    await asyncio.sleep(QUIET_LOOKS_AGAIN)
                self._last = self.now()
            yield

    def took(self, started: Moment) -> tuple[float, float]:
        """Seconds and processor seconds for the job that ends now and began at ``started``. Each
        second counts once, for the job that ends next, so the sum is the time that passed, with
        what lies between two jobs. A break does not count."""
        now, since = self.now(), started
        if self._last is not None and started[0] - self._last[0] < QUIET_PAUSE:
            since = self._last
        self._last = now
        seconds = max(0.0, now[0] - since[0])
        # A transcode that ended just now was somebody else's: no more than the cores can do.
        return seconds, min(max(0.0, now[1] - since[1]), seconds * (os.cpu_count() or 1))


@dataclass
class Limits:
    decoders: Decoders = field(default_factory=Decoders)
    buffers: Buffers = field(default_factory=Buffers)
    quiet: Quiet = field(default_factory=Quiet)
