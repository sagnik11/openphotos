"""Live updates: Postgres ``LISTEN openphotos_library`` fanned out to Server-Sent Event streams.

The change triggers (migration 0013) ``NOTIFY`` at commit with ``{library, seq, entity, id, op}``.
Each API process keeps one LISTEN connection (``ChangeHub``, started with the first stream) and
hands each notification to the streams of that library. Notifications arrive in commit order
and a library's numbers are dense, so a stream that sees a gap (the LISTEN connection dropped,
or a stream fell behind) reads what it missed from ``library_changes`` instead. A reconnecting
client sends ``Last-Event-ID`` and gets the changes after it the same way.

The stream format (server/README.md, "Live updates")::

    retry: 3000

    id: 41
    event: hello
    data: {"seq": 41}

    id: 42
    event: change
    data: {"seq": 42, "entity": "asset", "id": "...", "op": "upsert"}

    : ping

``reset`` (with the current number as its id) replaces a replay that would be too long: the
client then syncs with ``GET /api/changes`` from its own cursor, or reloads.
"""

import asyncio
import contextlib
import json
import logging
import uuid
from collections.abc import AsyncGenerator, AsyncIterator
from dataclasses import dataclass, field

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from openphotos.library.changes import ChangeRecord, records_after
from openphotos.library.listing import last_seq

log = logging.getLogger("openphotos.events")

CHANNEL = "openphotos_library"
QUEUE_SIZE = 1000
REPLAY_LIMIT = 500  # longer backlogs get a ``reset`` instead
RETRY_MS = 3000


class CatchUp:
    """Queue marker: read what may have been missed from the database."""


CATCH_UP = CatchUp()


@dataclass(eq=False)
class Subscription:
    library_id: uuid.UUID
    queue: asyncio.Queue[ChangeRecord | CatchUp] = field(
        default_factory=lambda: asyncio.Queue(QUEUE_SIZE)
    )

    def offer(self, item: ChangeRecord | CatchUp) -> None:
        try:
            self.queue.put_nowait(item)
        except asyncio.QueueFull:
            # Too far behind: drop the backlog and catch up from the database instead.
            while not self.queue.empty():
                self.queue.get_nowait()
            self.queue.put_nowait(CATCH_UP)


def parse_notification(payload: str) -> tuple[uuid.UUID, ChangeRecord] | None:
    try:
        data = json.loads(payload)
        record = ChangeRecord(
            seq=int(data["seq"]),
            entity=str(data["entity"]),
            entity_id=uuid.UUID(str(data["id"])),
            op=str(data["op"]),
        )
        return uuid.UUID(str(data["library"])), record
    except (ValueError, KeyError, TypeError):
        log.warning("ignored a malformed change notification")
        return None


class ChangeHub:
    """One LISTEN connection per process, shared by every event stream in it."""

    def __init__(self, listen_url: str, *, reconnect_delay: float = 2.0) -> None:
        self._listen_url = listen_url
        self._reconnect_delay = reconnect_delay
        self._subs: dict[uuid.UUID, set[Subscription]] = {}
        self._task: asyncio.Task[None] | None = None
        self.listening = asyncio.Event()

    @contextlib.asynccontextmanager
    async def subscribe(self, library_id: uuid.UUID) -> AsyncIterator[Subscription]:
        sub = Subscription(library_id)
        self._subs.setdefault(library_id, set()).add(sub)
        self._ensure_task()
        if self.listening.is_set():
            sub.offer(CATCH_UP)  # the stream reads its start point after this; see event_stream
        try:
            yield sub
        finally:
            subs = self._subs.get(library_id)
            if subs is not None:
                subs.discard(sub)
                if not subs:
                    del self._subs[library_id]

    def dispatch(self, payload: str) -> None:
        parsed = parse_notification(payload)
        if parsed is None:
            return
        library_id, record = parsed
        for sub in list(self._subs.get(library_id, ())):
            sub.offer(record)

    def _ensure_task(self) -> None:
        if self._task is None or self._task.done():
            self._task = asyncio.get_running_loop().create_task(self._run(), name="change-hub")

    def _catch_up_all(self) -> None:
        for subs in list(self._subs.values()):
            for sub in list(subs):
                sub.offer(CATCH_UP)

    async def _run(self) -> None:
        import psycopg

        while True:
            try:
                async with await psycopg.AsyncConnection.connect(
                    self._listen_url, autocommit=True
                ) as conn:
                    await conn.execute(f"LISTEN {CHANNEL}")
                    self.listening.set()
                    # Anything committed while there was no listener is read from the table.
                    self._catch_up_all()
                    async for notify in conn.notifies():
                        self.dispatch(notify.payload)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log.warning("change listener lost (%s); reconnecting", exc)
            finally:
                self.listening.clear()
            await asyncio.sleep(self._reconnect_delay)

    async def aclose(self) -> None:
        task, self._task = self._task, None
        if task is not None:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task


def format_event(event: str, data: object, event_id: int | None = None) -> str:
    lines = []
    if event_id is not None:
        lines.append(f"id: {event_id}")
    lines.append(f"event: {event}")
    lines.append(f"data: {json.dumps(data, separators=(',', ':'))}")
    return "\n".join(lines) + "\n\n"


def change_event(record: ChangeRecord) -> str:
    return format_event(
        "change",
        {"seq": record.seq, "entity": record.entity, "id": str(record.entity_id), "op": record.op},
        record.seq,
    )


def parse_last_event_id(value: str | None) -> int | None:
    if value is None:
        return None
    try:
        parsed = int(value.strip())
    except ValueError:
        return None
    return parsed if parsed >= 0 else None


async def event_stream(
    sessionmaker: async_sessionmaker[AsyncSession],
    hub: ChangeHub,
    library_id: uuid.UUID,
    *,
    last_event_id: int | None = None,
    heartbeat: float = 15.0,
) -> AsyncGenerator[str, None]:
    """The SSE body for one client. Subscribes before reading the start point, so a change that
    commits in between is either in the replay or in the queue (duplicates are skipped by number).
    """
    async with hub.subscribe(library_id) as sub:
        yield f"retry: {RETRY_MS}\n\n"
        async with sessionmaker() as db:
            current = await last_seq(db, library_id)
        sent: int
        if last_event_id is None or last_event_id > current:
            sent = current
            yield format_event("hello", {"seq": current}, current)
        else:
            sent = last_event_id
            async for chunk, upto in _replay(sessionmaker, library_id, sent):
                sent = upto
                yield chunk
        while True:
            try:
                item = await asyncio.wait_for(sub.queue.get(), timeout=heartbeat)
            except TimeoutError:
                yield ": ping\n\n"
                continue
            if isinstance(item, CatchUp) or item.seq > sent + 1:
                async for chunk, upto in _replay(sessionmaker, library_id, sent):
                    sent = upto
                    yield chunk
                continue
            if item.seq <= sent:
                continue  # already sent by a replay
            sent = item.seq
            yield change_event(item)


async def _replay(
    sessionmaker: async_sessionmaker[AsyncSession], library_id: uuid.UUID, after: int
) -> AsyncIterator[tuple[str, int]]:
    async with sessionmaker() as db:
        records = await records_after(db, library_id, after, REPLAY_LIMIT + 1)
        if len(records) > REPLAY_LIMIT:
            current = await last_seq(db, library_id)
            yield format_event("reset", {"seq": current}, current), current
            return
    for record in records:
        yield change_event(record), record.seq
