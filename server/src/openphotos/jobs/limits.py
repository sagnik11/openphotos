"""What jobs share inside one worker: the decoder slots, and the memory for originals.

Most of a photo's processing is waiting: for the database, for the bucket. The worker therefore runs
many more jobs at once than it has cores (``jobs_at_once``), and only the parts that need a core and
a lot of memory take turns:

* ``Decoders``: ``OPENPHOTOS_WORKER_MAX_CONCURRENCY`` slots for decoder children and ffmpeg. A
  large RAW or TIFF needs up to about 3 GiB in its child, so this is also what bounds the memory.
  The most urgent waiter (lowest priority number) goes first, then the one that waited longest.
  Background work (deep-zoom tiles, video) leaves one slot free when there is more than one, so a
  long transcode never keeps new photos without a thumbnail.
* ``Buffers``: how many bytes of decrypted originals the jobs may hold together, waiting for a slot
  or decoding. Forty phone photos fit; an original that is larger than the whole budget is handled
  alone.

A job that needs both takes the buffer first and holds it while it waits for the slot. The other
order would let two jobs wait for each other.
"""

import asyncio
import contextlib
import heapq
import itertools
from collections import deque
from collections.abc import AsyncIterator
from dataclasses import dataclass, field

JOBS_PER_SLOT = 8  # enough to keep a core busy with the database 250 ms away (measured)
MAX_JOBS = 24
DEFAULT_BUFFER_BYTES = 256 * 1024 * 1024


def jobs_at_once(slots: int) -> int:
    """How many jobs a worker with ``slots`` decoder slots runs at the same time, waiting ones
    included."""
    return max(slots, min(slots * JOBS_PER_SLOT, MAX_JOBS))


def background_slots(slots: int) -> int:
    return max(1, slots - 1)


@dataclass(order=True)
class _Waiter:
    priority: int
    order: int
    background: bool = field(compare=False)
    granted: asyncio.Future[None] = field(compare=False)


class Decoders:
    def __init__(self, slots: int = 1) -> None:
        self.slots = slots
        self._busy = 0
        self._background = 0
        self._waiting: list[_Waiter] = []
        self._order = itertools.count()

    @property
    def waiting(self) -> int:
        """Urgent jobs that wait for a slot."""
        return sum(not w.background and not w.granted.done() for w in self._waiting)

    @property
    def blocked(self) -> bool:
        """Background work holds every slot (possible only with one): urgent jobs cannot start."""
        return self._background >= self.slots

    @contextlib.asynccontextmanager
    async def slot(self, priority: int, *, background: bool = False) -> AsyncIterator[None]:
        waiter = _Waiter(
            priority, next(self._order), background, asyncio.get_running_loop().create_future()
        )
        heapq.heappush(self._waiting, waiter)
        self._grant()
        try:
            await waiter.granted
        except asyncio.CancelledError:
            if waiter.granted.done() and not waiter.granted.cancelled():
                self._release(background)  # granted and cancelled at the same moment
            else:
                waiter.granted.cancel()
                self._grant()
            raise
        try:
            yield
        finally:
            self._release(background)

    def _release(self, background: bool) -> None:
        self._busy -= 1
        self._background -= background
        self._grant()

    def _grant(self) -> None:
        held_back = []
        while self._waiting and self._busy < self.slots:
            waiter = heapq.heappop(self._waiting)
            if waiter.granted.done():  # cancelled while it waited
                continue
            if waiter.background and self._background >= background_slots(self.slots):
                held_back.append(waiter)
                continue
            self._busy += 1
            self._background += waiter.background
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


@dataclass
class Limits:
    decoders: Decoders = field(default_factory=Decoders)
    buffers: Buffers = field(default_factory=Buffers)
