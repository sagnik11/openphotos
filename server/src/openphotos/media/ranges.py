"""Many pieces of one large encrypted file, with few requests and a limit on what is read.

A request to the bucket takes about 260 ms before the first byte, whatever its size. So pieces that
lie close together are read in one go with what is between them, long stretches are read in parts of
``PART`` bytes, and several requests are under way at once, up to ``AHEAD_BYTES``. ``stream`` hands
the pieces out in the order they were asked for and holds no more than that in memory.

``Budget`` counts what the bucket sends (ciphertext, in whole chunks). The caller finds out with
``total_cost`` before anything is read; ``read`` refuses to go past the limit as well.
"""

import asyncio
from collections import deque
from collections.abc import AsyncIterator, Sequence
from contextlib import suppress
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

from openphotos.crypto.errors import FormatError
from openphotos.crypto.keks import Kek
from openphotos.crypto.store import EncryptedStore, fetch_window
from openphotos.media.delivery import Target
from openphotos.media.mp4index import Ints
from openphotos.storage.types import ByteRange

PART = 8 * 1024 * 1024
GAP = 1024 * 1024  # cheaper to read than another request
AHEAD = 6
AHEAD_BYTES = 6 * PART
MAX_REQUESTS = 400  # for one call; an ordinary one needs fewer than 40


class OverBudget(Exception):  # noqa: N818
    """This would read more than one call may, or in too many pieces."""

    def __init__(self, cost: int, left: int) -> None:
        super().__init__(f"{cost} bytes to read, {left} left")
        self.cost, self.left = cost, left


@dataclass
class Budget:
    limit: int
    spent: int = 0
    requests: int = 0

    @property
    def left(self) -> int:
        return self.limit - self.spent

    def take(self, cost: int) -> None:
        if cost > self.left or self.requests >= MAX_REQUESTS:
            raise OverBudget(cost, self.left)
        self.spent += cost
        self.requests += 1


class Reader(Protocol):
    size: int

    def cost(self, offset: int, length: int) -> int: ...

    async def read(self, offset: int, length: int) -> bytes:
        """Exactly these bytes."""
        ...


class BucketReader:
    """An encrypted object, by range."""

    def __init__(self, store: EncryptedStore, target: Target, kek: Kek, budget: Budget) -> None:
        self._store, self._target, self._kek = store, target, kek
        self.budget = budget
        self.size = target.plaintext_bytes

    def cost(self, offset: int, length: int) -> int:
        _, fetch = fetch_window(offset, offset + length - 1, self.size)
        return 0 if fetch.end is None else fetch.end - fetch.start + 1

    async def read(self, offset: int, length: int) -> bytes:
        if length <= 0:
            return b""
        self.budget.take(self.cost(offset, length))
        stream = await self._store.get_range(
            self._target.key,
            ByteRange(offset, offset + length - 1),
            kek=self._kek,
            expect=self._target.expect,
            header=self._target.header,
            plaintext_bytes=self.size,
        )
        out = bytearray()
        try:
            async for chunk in stream:
                out += chunk
        finally:
            close = getattr(stream, "aclose", None)
            if close is not None:
                await close()
        if len(out) != length:
            raise FormatError("a range of another length")
        return bytes(out)


class FileReader:
    """A file in scratch space. It costs nothing."""

    def __init__(self, path: Path) -> None:
        self._path = path
        self.size = path.stat().st_size

    def cost(self, offset: int, length: int) -> int:
        return 0

    async def read(self, offset: int, length: int) -> bytes:
        def get() -> bytes:
            with self._path.open("rb") as f:
                f.seek(offset)
                return f.read(length)

        return await asyncio.to_thread(get)


@dataclass
class Fetch:
    """One request and the pieces to cut out of its answer: (offset in it, length)."""

    start: int
    stop: int
    pieces: list[tuple[int, int]] = field(default_factory=list)


def plan(offsets: Ints, sizes: Ints, *, whole: bool = False) -> list[Fetch]:
    """The requests for these pieces, in their order. ``whole``: each piece comes out in one, for
    somebody who has to look into it; otherwise neighbours are joined and long ones are cut."""
    out: list[Fetch] = []
    joined: list[tuple[int, int]] = []
    for start, size in zip(offsets.tolist(), sizes.tolist(), strict=True):
        if size <= 0:
            continue
        if not whole and joined and joined[-1][1] == start:
            joined[-1] = (joined[-1][0], start + size)
        else:
            joined.append((start, start + size))
    for start, stop in joined:
        while start < stop:
            last = out[-1] if out else None
            near = last is not None and 0 <= start - last.stop <= GAP
            if last is None or not near or (stop if whole else start + 1) - last.start > PART:
                last = Fetch(start, start)
                out.append(last)
            end = stop if whole else min(stop, last.start + PART)
            last.pieces.append((start - last.start, end - start))
            last.stop = start = end
    return out


def affordable(reader: Reader, fetches: Sequence[Fetch], limit: int) -> bool:
    """At most ``limit`` bytes, and half the requests a call has."""
    return len(fetches) <= MAX_REQUESTS // 2 and total_cost(reader, fetches) <= limit


def total_cost(reader: Reader, fetches: Sequence[Fetch]) -> int:
    return sum(reader.cost(f.start, f.stop - f.start) for f in fetches)


async def stream(reader: Reader, fetches: Sequence[Fetch]) -> AsyncIterator[bytes]:
    """The pieces of ``fetches``, in order. Close it (``aclose``) when it is not read to its end."""
    waiting: deque[tuple[Fetch, asyncio.Task[bytes]]] = deque()
    todo = deque(fetches)
    held = 0
    try:
        while todo or waiting:
            while todo and len(waiting) < AHEAD:
                size = todo[0].stop - todo[0].start
                if waiting and held + size > AHEAD_BYTES:
                    break
                fetch = todo.popleft()
                held += size
                waiting.append((fetch, asyncio.create_task(reader.read(fetch.start, size))))
            fetch, task = waiting[0]
            data = await task
            waiting.popleft()
            for offset, length in fetch.pieces:
                yield data[offset : offset + length]
            held -= fetch.stop - fetch.start
    finally:
        for _, task in waiting:
            task.cancel()
        for _, task in waiting:
            with suppress(BaseException):
                await task
