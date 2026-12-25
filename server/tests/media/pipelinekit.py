"""A stand-in for the live setup: the real worker loop, handlers and decoder, with the database
and the bucket far away. ``test_pipeline_cost.py`` uses it, and as a script it measures how many
photos a minute the worker gets through:

    OPENPHOTOS_TEST_DATABASE_URL=postgresql+psycopg://... \
        taskset -c 0,1 uv run python tests/media/pipelinekit.py --photos 24 --rtt-ms 230

``DistantDatabase`` is a TCP proxy in front of Postgres that delays every byte by half a round
trip each way and counts the round trips. ``DistantStore`` is a ``MemoryStore`` with the time to
first byte and the bandwidth of a bucket, and a count of the requests. ``taskset`` stands for the
size of the container. The database must be a throwaway one: every table is emptied.
"""

import argparse
import asyncio
import collections
import contextlib
import logging
import os
import re
import sys
import time
import uuid
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any, cast

import imagekit as ik
import mediakit as mk
import sqlalchemy as sa
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from openphotos.config import Settings
from openphotos.crypto.keks import Kek, KekKind
from openphotos.crypto.ophe import Role
from openphotos.crypto.store import EncryptedStore
from openphotos.db.models import Asset, Base, Library, StoredObject, User
from openphotos.db.session import create_engine, create_sessionmaker, worker_engine
from openphotos.ids import uuid7
from openphotos.jobs.registry import load_handlers
from openphotos.jobs.runner import Worker, listen_dsn
from openphotos.keys.keyring import Keyring
from openphotos.keys.repo import KeyRepository
from openphotos.storage.memory import MemoryStore
from openphotos.storage.types import ByteRange, ObjectInfo, PartRef
from openphotos.uploads.service import enqueue_pipeline

SM = async_sessionmaker[AsyncSession]
_SQL = re.compile(rb"(?:SELECT|INSERT|UPDATE|DELETE|WITH|BEGIN|COMMIT|ROLLBACK|LISTEN)[^\0]{0,90}")


_DEAD = "SELECT stage, error FROM jobs WHERE status NOT IN ('queued', 'running', 'succeeded')"


WINDOW = 10 * 1448  # what a TCP connection sends before the first acknowledgement


def slow_start_waits(size: int, window: int = WINDOW) -> int:
    """How often a sender waits for an acknowledgement in ``size`` bytes, doubling each time."""
    waits = 0
    while size > window:
        size -= window
        window *= 2
        waits += 1
    return waits


class DistantDatabase:
    """``async with DistantDatabase(url, rtt) as far``: use ``far.url`` instead of ``url``. With
    ``slow_start`` a large answer takes the time it does on a real line: a connection that was idle
    starts with a small window (Linux, ``tcp_slow_start_after_idle``)."""

    def __init__(self, url: str, rtt: float, *, slow_start: bool = False) -> None:
        self._rtt = rtt
        self._slow_start = slow_start
        self.bytes_down = 0
        self._target = make_url(url)
        self._delay = rtt / 2
        self._server: asyncio.Server | None = None
        self._tasks: set[asyncio.Task[None]] = set()
        self.round_trips = 0
        self.statements: collections.Counter[str] = collections.Counter()

    async def __aenter__(self) -> "DistantDatabase":
        self._server = await asyncio.start_server(self._serve, "127.0.0.1", 0)
        return self

    async def __aexit__(self, *exc: object) -> None:
        assert self._server is not None
        self._server.close()
        for task in list(self._tasks):
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)

    @property
    def url(self) -> str:
        assert self._server is not None
        port = self._server.sockets[0].getsockname()[1]
        return self._target.set(host="127.0.0.1", port=port).render_as_string(hide_password=False)

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        up_reader, up_writer = await asyncio.open_connection(
            self._target.host, self._target.port or 5432
        )
        window, sent, begun, last = WINDOW, 0, 0.0, 0.0

        def leaves(size: int) -> float:
            """When the last of these bytes leaves the server."""
            nonlocal window, sent, begun, last
            now = time.monotonic()
            if now - last > self._rtt + 0.2:  # idle for longer than a retransmission takes
                window, sent, begun = WINDOW, 0, now
            elif now - begun > self._rtt:
                sent, begun = 0, now
            while sent + size > window:
                size -= window - sent
                window, sent, begun = window * 2, 0, begun + self._rtt
            sent += size
            last = max(now, begun)
            return last

        waiting = False  # the client has asked something the server has not answered yet

        async def pump(src: asyncio.StreamReader, dst: asyncio.StreamWriter, asks: bool) -> None:
            nonlocal waiting
            queue: asyncio.Queue[tuple[float, bytes]] = asyncio.Queue()

            async def deliver() -> None:
                while True:
                    due, data = await queue.get()
                    await asyncio.sleep(max(0.0, due - time.monotonic()))
                    if not data:
                        with contextlib.suppress(Exception):
                            dst.close()
                        return
                    dst.write(data)

            out = asyncio.create_task(deliver())
            try:
                while True:
                    data = await src.read(65536)
                    if asks and data and not waiting:
                        waiting = True
                        self.round_trips += 1
                        found = _SQL.search(data)
                        text = found.group().decode("latin-1") if found else "(prepared, or ping)"
                        self.statements[" ".join(text.split())[:70]] += 1
                    elif not asks and data:
                        waiting = False
                        self.bytes_down += len(data)
                    at = leaves(len(data)) if self._slow_start and not asks else time.monotonic()
                    queue.put_nowait((at + self._delay, data))
                    if not data:
                        await out
                        return
            except (ConnectionError, asyncio.CancelledError):
                out.cancel()

        for coro in (pump(reader, up_writer, True), pump(up_reader, writer, False)):
            task = asyncio.create_task(coro)
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)


@dataclass(eq=False)  # a store is itself, and can be a key
class DistantStore(MemoryStore):
    """``first_byte`` or ``write`` seconds until a request answers, and ``bandwidth`` bytes a
    second."""

    first_byte: float = 0.0
    write: float = 0.0
    bandwidth: float = float("inf")
    requests: collections.Counter[str] = field(default_factory=collections.Counter)

    def __post_init__(self) -> None:
        MemoryStore.__init__(self)

    async def put(self, key: str, body: Any, **kwargs: Any) -> ObjectInfo:
        info = await MemoryStore.put(self, key, body, **kwargs)
        self.requests["put"] += 1
        await asyncio.sleep(self.write + info.size / self.bandwidth)
        return info

    async def get(self, key: str, *, byte_range: ByteRange | None = None) -> AsyncIterator[bytes]:
        self.requests["get"] += 1
        await asyncio.sleep(self.first_byte)
        source = await MemoryStore.get(self, key, byte_range=byte_range)

        async def paced() -> AsyncIterator[bytes]:
            async for chunk in source:
                await asyncio.sleep(len(chunk) / self.bandwidth)
                yield chunk

        return paced()

    async def upload_part(self, key: str, upload_id: str, part_number: int, body: bytes) -> PartRef:
        self.requests["upload_part"] += 1
        await asyncio.sleep(self.write + len(body) / self.bandwidth)
        return await MemoryStore.upload_part(self, key, upload_id, part_number, body)

    async def delete(self, keys: Sequence[str]) -> None:
        self.requests["delete"] += 1
        await asyncio.sleep(self.first_byte)
        await MemoryStore.delete(self, keys)


class OneKey:
    """The keyring of one library, with the query the real one makes for the active version."""

    def __init__(self, kek: Kek) -> None:
        self.kek = kek
        self.status = SimpleNamespace(code="ready")

    async def library_kek(
        self, repo: KeyRepository, library_id: uuid.UUID, version: int | None = None
    ) -> Kek:
        if version is None:
            assert await repo.library_key_version(library_id) == self.kek.version
        return self.kek


@dataclass
class PhotoLibrary:
    """One library, reached without the delay and without being counted."""

    sm: SM
    id: uuid.UUID
    kek: Kek

    @classmethod
    async def create(cls, sm: SM) -> "PhotoLibrary":
        async with sm() as db:
            user = User(email="pipeline@example.test", display_name="P", role="owner")
            db.add(user)
            await db.flush()
            library = Library(owner_id=user.id, name="Test")
            db.add(library)
            await db.commit()
            return cls(sm, library.id, Kek(KekKind.LIBRARY, library.id, 1, bytes(range(32))))

    async def upload(self, store: MemoryStore, data: bytes) -> uuid.UUID:
        """A finished upload: the encrypted original, its rows, and the jobs the API queues."""
        asset_id, object_id = uuid7(), uuid7()
        key = f"o/ab/{object_id}"
        near = MemoryStore()
        stored = await EncryptedStore(near).put(
            key, data, kek=self.kek, role=Role.ORIGINAL, object_id=object_id, size=len(data)
        )
        store._objects.update(near._objects)
        now = datetime.now(UTC)
        async with self.sm() as db:
            db.add(
                Asset(
                    id=asset_id,
                    library_id=self.id,
                    sha256=asset_id.hex + uuid7().hex,
                    file_name=f"DSC_{object_id.hex[-6:]}.jpg",
                    mime="image/jpeg",
                    kind="photo",
                    bytes=len(data),
                    uploaded_at=now,
                )
            )
            await db.flush()
            db.add(
                StoredObject(
                    id=object_id,
                    library_id=self.id,
                    asset_id=asset_id,
                    role="original",
                    key=key,
                    bytes=stored.ciphertext_bytes,
                    crypto_header=stored.header,
                    plaintext_bytes=stored.plaintext_bytes,
                    library_key_version=1,
                )
            )
            upload = SimpleNamespace(
                library_id=self.id,
                capture_hints={},
                client_modified_at=None,
                is_raw=False,
                kind="photo",
            )
            await enqueue_pipeline(db, cast(Any, upload), asset_id, now=now)
            await db.commit()
        return asset_id

    async def left(self, *stages: str) -> int:
        """Jobs that are not finished, of these stages or of all."""
        async with self.sm() as db:
            query = "SELECT count(*) FROM jobs WHERE status IN ('queued', 'running')"
            if stages:
                query += " AND stage = ANY(:stages)"
            params = {"stages": list(stages)} if stages else {}
            return int(await db.scalar(sa.text(query), params) or 0)

    async def finished(self, *stages: str) -> None:
        while await self.left(*stages):  # noqa: ASYNC110 - the database has no event for it
            await asyncio.sleep(0.1)
        async with self.sm() as db:
            dead = (await db.execute(sa.text(_DEAD))).all()
        if dead:  # a job that gave up is cheap and fast, and no result
            raise AssertionError(f"jobs failed: {dead}")


def photo(seed: int, width: int = 6000, height: int = 4000, quality: int = 88) -> bytes:
    """A camera JPEG: natural-image statistics, EXIF with a date and a position."""
    exif = mk.full_exif(gps=mk.gps_ifd(15.4909, 73.8278, alt=12.5, direction=90))
    picture = ik.photo_like(seed, width, height)
    return ik.jpeg_with_app1(picture.jpegsave_buffer(Q=quality, keep=0), exif)


class PipelineWorker(Worker):
    """The worker with every handler registered, but the recurring stages never due."""

    async def _schedule(self) -> None:
        return None


@contextlib.asynccontextmanager
async def running_worker(
    database_url: str,
    store: MemoryStore,
    kek: Kek,
    *,
    slots: int = 2,
    listen: bool = True,
    **more: Any,
) -> AsyncIterator[Worker]:
    settings = Settings(
        database_url=database_url, worker_max_concurrency=slots, log_format="console", **more
    )
    engine = worker_engine(settings, slots=slots)
    worker = PipelineWorker(
        create_sessionmaker(engine),
        settings,
        cast(Keyring, OneKey(kek)),
        store_factory=lambda: store,
        registry=load_handlers(),
        listen_url=listen_dsn(database_url) if listen else None,
        max_concurrency=slots,
        poll_interval=settings.worker_poll_seconds,
    )
    stop = asyncio.Event()
    task = asyncio.create_task(worker.run(stop))
    try:
        yield worker
    finally:
        stop.set()
        await task
        await engine.dispose()


def empty_database(url: str) -> None:
    engine = sa.create_engine(url)
    with engine.begin() as conn:
        names = ", ".join(t.name for t in Base.metadata.sorted_tables)
        conn.execute(sa.text(f"TRUNCATE {names} CASCADE"))
    engine.dispose()


_REPORT = sa.text(
    "SELECT stage, status, count(*) AS n, min(updated_at) AS first, max(updated_at) AS last, "
    "percentile_cont(0.5) WITHIN GROUP (ORDER BY extract(epoch FROM updated_at - created_at)) "
    "AS median FROM jobs WHERE created_at >= :since GROUP BY 1, 2 ORDER BY 1, 2"
)


async def measure(args: argparse.Namespace, url: str) -> None:
    photos = [photo(seed) for seed in range(3)]
    print("photos of", [round(len(p) / 1e6, 1) for p in photos], "MB")
    near = create_engine(url)
    library = await PhotoLibrary.create(create_sessionmaker(near))
    store = DistantStore(first_byte=0.12, write=0.25, bandwidth=25e6)
    async with (
        DistantDatabase(url, args.rtt_ms / 1000) as far,
        running_worker(far.url, store, library.kek, slots=args.slots),
    ):
        await asyncio.sleep(8 + args.rtt_ms / 20)  # connected, and the first cycles are over
        for count in (1, args.photos):
            trips, requests = far.round_trips, sum(store.requests.values())
            before = collections.Counter(far.statements)
            wall, started = datetime.now(UTC), time.monotonic()
            for n in range(count):
                await library.upload(store, photos[n % len(photos)])
            await library.finished("thumb")
            ready = time.monotonic() - started
            await library.finished()
            done = time.monotonic() - started
            print(
                f"\n{count} photo(s): thumbnails after {ready:.1f} s ({60 * count / ready:.1f} a "
                f"minute), everything after {done:.1f} s ({60 * count / done:.1f} a minute)"
            )
            async with library.sm() as db:
                for r in await db.execute(_REPORT, {"since": wall}):
                    first, last = ((t - wall).total_seconds() for t in (r.first, r.last))
                    print(
                        f"  {r.stage:10s} {r.status:10s} {r.n:4d}  first {first:6.1f} s  "
                        f"median {r.median:6.1f} s  last {last:6.1f} s"
                    )
            asked = sum(store.requests.values()) - requests
            print(
                f"  per photo: {(far.round_trips - trips) / count:.1f} round trips to the "
                f"database, {asked / count:.1f} bucket requests"
            )
            if args.statements:
                for text, n in (far.statements - before).most_common(40):
                    print(f"  {n / count:6.1f}  {text}")
    await near.dispose()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--photos", type=int, default=24)
    parser.add_argument("--rtt-ms", type=float, default=230)
    parser.add_argument("--slots", type=int, default=2)
    parser.add_argument("--statements", action="store_true", help="what the round trips were")
    parser.add_argument("--log", action="store_true", help="the worker's log")
    args = parser.parse_args()
    if args.log:
        logging.basicConfig(level=logging.INFO, format="%(relativeCreated)d %(message)s")
    url = os.environ["OPENPHOTOS_TEST_DATABASE_URL"]
    empty_database(url)
    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    asyncio.run(measure(args, url))


if __name__ == "__main__":
    main()
