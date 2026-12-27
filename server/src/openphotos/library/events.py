"""Live updates: Postgres ``LISTEN`` fanned out to Server-Sent Event streams.

Four channels, one LISTEN connection per API process (``ChangeHub``, started with the first
stream):

* ``openphotos_library`` (migration 0013): ``{library, seq, entity, id, op}`` for the user's own
  library. Notifications arrive in commit order and a library's numbers are dense, so a stream
  that sees a gap (the LISTEN connection dropped, or a stream fell behind) reads what it missed
  from ``library_changes`` instead. A reconnecting client sends ``Last-Event-ID`` and gets the
  changes after it the same way.
* ``openphotos_album`` (migration 0016, SHR-5): ``{album, library, entity, id, op, user,
  foreign}`` for albums that are shared. These are routed per album, not per library: a
  recipient's stream watches the albums shared with them, so it hears about assets added,
  changed or removed (``entity`` "asset"), a rename or deletion ("album"), and its own share
  being created, changed or revoked ("share"; the hub starts or stops watching the album at that
  moment, so a revoked recipient hears nothing more about it). The owner's stream gets the share
  events of their albums and changes to assets that contributors added from their own libraries
  (``foreign``), which the owner's ``library_changes`` cannot list. An asset event with a
  ``user`` is for that person alone: only the photo's location changed, and they are one of
  those who may know it (OP-063, migration 0023); the others must not learn of it.
  Album events have no sequence number: they are hints to reload the album
  (``GET /api/albums/{id}`` and ``GET /api/assets?album=``), and ``shared-reset`` tells
  the client to reload every shared album after events may have been missed.

* ``openphotos_sharing`` (migration 0034), without content: the shared library was switched, or
  who belongs to it changed (``openphotos.sharing.library``). Every stream then reads again whose
  photos its user sees, and watches those libraries on the first channel. A change to a photo in
  one of them, or to whose photos they are, becomes an ``others`` event: it says that something is
  different and nothing about what, at most once in ``OTHERS_SECONDS``. The client then asks for its
  lists again. Somebody who sees no photos of others never gets one.

* ``openphotos_keys``: the key state changed in some process. Not sent to any stream: ``on_keys``
  is called, also when the connection comes up, since a change may have been missed until then.

The stream format (server/README.md, "Live updates")::

    retry: 3000

    id: 41
    event: hello
    data: {"seq": 41}

    id: 42
    event: change
    data: {"seq": 42, "entity": "asset", "id": "...", "op": "upsert"}

    event: album
    data: {"album": "...", "entity": "asset", "id": "...", "op": "upsert"}

    event: shared-reset
    data: {}

    event: others
    data: {}

    : ping

``reset`` (with the current number as its id) replaces a replay that would be too long: the
client then syncs with ``GET /api/changes`` from its own cursor, or reloads. ``album``,
``shared-reset`` and ``others`` carry no ``id``, so ``Last-Event-ID`` stays the library's number.
"""

import asyncio
import contextlib
import json
import logging
import random
import uuid
from collections.abc import AsyncGenerator, AsyncIterator, Callable, Iterable
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from openphotos.db.models import AlbumShare
from openphotos.keys.repo import KEYS_NOTIFY_CHANNEL
from openphotos.library.changes import ChangeRecord, records_after
from openphotos.library.listing import last_seq
from openphotos.sharing.library import read_others, switches

log = logging.getLogger("openphotos.events")

CHANNEL = "openphotos_library"
ALBUM_CHANNEL = "openphotos_album"
SHARING_CHANNEL = "openphotos_sharing"
QUEUE_SIZE = 1000
REPLAY_LIMIT = 500  # longer backlogs get a ``reset`` instead
RETRY_MS = 3000
OTHERS_SECONDS = 3.0


@dataclass(frozen=True)
class CatchUp:
    """Queue marker: read what may have been missed from the database. ``resync``: album
    events may have been lost too (the listener reconnected, or the queue overflowed)."""

    resync: bool = False


CATCH_UP = CatchUp()
RESYNC = CatchUp(resync=True)


@dataclass(frozen=True)
class Closed:
    """Queue marker: the server is shutting down; the stream ends."""


CLOSED = Closed()


@dataclass(frozen=True)
class Others:
    """Queue marker: a photo changed in a library of somebody else that is watched, or (``who``)
    whose photos this user sees may have."""

    who: bool = False


OTHERS = Others()
WHO = Others(who=True)


@dataclass(frozen=True)
class AlbumEvent:
    album_id: uuid.UUID
    library_id: uuid.UUID  # the album's library (its owner's)
    entity: str  # asset | album | share
    entity_id: uuid.UUID
    op: str  # upsert | delete
    # Share events: the recipient (null while pending). Asset events: the only person to tell, or
    # null for everyone who sees the album.
    user_id: uuid.UUID | None
    foreign: bool  # asset events: the asset lives in another library than the album


QueueItem = ChangeRecord | CatchUp | AlbumEvent | Others | Closed


@dataclass(eq=False)
class Subscription:
    library_id: uuid.UUID
    user_id: uuid.UUID | None = None
    albums: set[uuid.UUID] = field(default_factory=set)  # shared albums being watched
    others: set[uuid.UUID] = field(default_factory=set)  # libraries of the shared library
    others_queued: bool = False  # an ``OTHERS`` is in the queue: one is enough
    queue: asyncio.Queue[QueueItem] = field(default_factory=lambda: asyncio.Queue(QUEUE_SIZE))
    closed: bool = False

    def close(self) -> None:
        """Ends the stream: whatever is queued is dropped, the next read is ``CLOSED``."""
        self.closed = True
        while not self.queue.empty():
            self.queue.get_nowait()
        self.queue.put_nowait(CLOSED)

    def offer(self, item: QueueItem) -> None:
        if self.closed:
            return
        try:
            self.queue.put_nowait(item)
        except asyncio.QueueFull:
            # Too far behind: drop the backlog and catch up from the database instead.
            while not self.queue.empty():
                self.queue.get_nowait()
            self.queue.put_nowait(RESYNC)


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


def parse_album_notification(payload: str) -> AlbumEvent | None:
    try:
        data = json.loads(payload)
        user = data.get("user")
        return AlbumEvent(
            album_id=uuid.UUID(str(data["album"])),
            library_id=uuid.UUID(str(data["library"])),
            entity=str(data["entity"]),
            entity_id=uuid.UUID(str(data["id"])),
            op=str(data["op"]),
            user_id=uuid.UUID(str(user)) if user else None,
            foreign=bool(data.get("foreign")),
        )
    except (ValueError, KeyError, TypeError, AttributeError):
        log.warning("ignored a malformed album notification")
        return None


class ChangeHub:
    """One LISTEN connection per process, shared by every event stream in it."""

    def __init__(
        self,
        listen_url: str,
        *,
        reconnect_delay: float = 1.0,
        max_reconnect_delay: float = 30.0,
        probe_interval: float = 30.0,
        on_keys: Callable[[], None] = lambda: None,
    ) -> None:
        self._listen_url = listen_url
        self._reconnect_delay = reconnect_delay  # first wait; doubles up to the maximum
        self._max_reconnect_delay = max_reconnect_delay
        self._probe_interval = probe_interval  # quiet time after which the connection is tested
        self._on_keys = on_keys
        self._closing = False
        self._subs: dict[uuid.UUID, set[Subscription]] = {}
        self._user_subs: dict[uuid.UUID, set[Subscription]] = {}
        self._album_subs: dict[uuid.UUID, set[Subscription]] = {}
        self._other_subs: dict[uuid.UUID, set[Subscription]] = {}
        self._task: asyncio.Task[None] | None = None
        self.listening = asyncio.Event()

    @contextlib.asynccontextmanager
    async def subscribe(
        self,
        library_id: uuid.UUID,
        *,
        user_id: uuid.UUID | None = None,
        albums: Iterable[uuid.UUID] = (),
    ) -> AsyncIterator[Subscription]:
        sub = Subscription(library_id, user_id)
        if self._closing:
            sub.close()  # shutting down: the stream ends at once
        self._subs.setdefault(library_id, set()).add(sub)
        if user_id is not None:
            self._user_subs.setdefault(user_id, set()).add(sub)
        self.set_albums(sub, albums)
        if not self._closing:
            self._ensure_task()
        if self.listening.is_set() and not self._closing:
            sub.offer(CATCH_UP)  # the stream reads its start point after this; see event_stream
        try:
            yield sub
        finally:
            _discard(self._subs, library_id, sub)
            if user_id is not None:
                _discard(self._user_subs, user_id, sub)
            self.set_albums(sub, ())
            self.set_others(sub, ())

    def watch(self, sub: Subscription, album_id: uuid.UUID) -> None:
        sub.albums.add(album_id)
        self._album_subs.setdefault(album_id, set()).add(sub)

    def unwatch(self, sub: Subscription, album_id: uuid.UUID) -> None:
        sub.albums.discard(album_id)
        _discard(self._album_subs, album_id, sub)

    def set_albums(self, sub: Subscription, albums: Iterable[uuid.UUID]) -> None:
        wanted = set(albums)
        for album_id in sub.albums - wanted:
            self.unwatch(sub, album_id)
        for album_id in wanted - sub.albums:
            self.watch(sub, album_id)

    def set_others(self, sub: Subscription, libraries: Iterable[uuid.UUID]) -> None:
        wanted = set(libraries)
        for library_id in sub.others - wanted:
            _discard(self._other_subs, library_id, sub)
        for library_id in wanted - sub.others:
            self._other_subs.setdefault(library_id, set()).add(sub)
        sub.others = wanted

    def dispatch_sharing(self) -> None:
        for subs in list(self._subs.values()):
            for sub in list(subs):
                sub.offer(WHO)

    def dispatch(self, payload: str) -> None:
        parsed = parse_notification(payload)
        if parsed is None:
            return
        library_id, record = parsed
        for sub in list(self._subs.get(library_id, ())):
            sub.offer(record)
        if record.entity == "asset":
            for sub in list(self._other_subs.get(library_id, ())):
                if not sub.others_queued:
                    sub.others_queued = True
                    sub.offer(OTHERS)

    def dispatch_album(self, payload: str) -> None:
        event = parse_album_notification(payload)
        if event is None:
            return
        targets: set[Subscription] = set()
        if event.entity == "share":
            # The recipient: start or stop watching now, before any later event is routed.
            for sub in list(self._user_subs.get(event.user_id, ())) if event.user_id else ():
                if event.op == "upsert":
                    self.watch(sub, event.album_id)
                else:
                    self.unwatch(sub, event.album_id)
                targets.add(sub)
            targets |= self._subs.get(event.library_id, set())  # the album's owner
        elif event.user_id is not None:
            targets |= {
                sub
                for sub in self._user_subs.get(event.user_id, ())
                if event.album_id in sub.albums or sub.library_id == event.library_id
            }
        else:
            targets |= self._album_subs.get(event.album_id, set())
            if event.entity == "asset" and event.foreign:
                targets |= self._subs.get(event.library_id, set())
        for sub in targets:
            sub.offer(event)

    def _ensure_task(self) -> None:
        if self._task is None or self._task.done():
            self._task = asyncio.get_running_loop().create_task(self._run(), name="change-hub")

    def _catch_up_all(self) -> None:
        for subs in list(self._subs.values()):
            for sub in list(subs):
                sub.offer(RESYNC)

    def _delay(self, failures: int) -> float:
        """Wait before reconnect number ``failures`` (1 for the first): exponential with jitter."""
        base = min(self._max_reconnect_delay, self._reconnect_delay * 2 ** max(0, failures - 1))
        return base * random.uniform(0.75, 1.25)  # noqa: S311 - jitter, not security

    async def _listen(self, conn: Any) -> None:
        """Dispatches notifications until the connection fails. A connection can die without
        telling us (a firewall drops it, the server host goes away), so after a quiet period the
        connection is tested: ``SELECT 1`` fails on a dead one, and the caller reconnects."""
        async for notify in conn.notifies(timeout=self._probe_interval):
            if notify.channel == KEYS_NOTIFY_CHANNEL:
                self._on_keys()
            elif notify.channel == ALBUM_CHANNEL:
                self.dispatch_album(notify.payload)
            elif notify.channel == SHARING_CHANNEL:
                self.dispatch_sharing()
            else:
                self.dispatch(notify.payload)
        await conn.execute("SELECT 1")

    async def _run(self) -> None:
        import psycopg

        failures = 0
        wait = self._reconnect_delay
        while not self._closing:
            try:
                async with await psycopg.AsyncConnection.connect(
                    self._listen_url,
                    autocommit=True,
                    connect_timeout=10,
                    keepalives=1,
                    keepalives_idle=30,
                    keepalives_interval=10,
                    keepalives_count=3,
                ) as conn:
                    await conn.execute(f"LISTEN {CHANNEL}")
                    await conn.execute(f"LISTEN {ALBUM_CHANNEL}")
                    await conn.execute(f"LISTEN {SHARING_CHANNEL}")
                    await conn.execute(f"LISTEN {KEYS_NOTIFY_CHANNEL}")
                    if failures:
                        log.info("change listener reconnected after %d failed attempts", failures)
                    failures = 0
                    self._on_keys()
                    self.listening.set()
                    # Anything committed while there was no listener is read from the table:
                    # every open stream replays what it missed, or gets a ``reset``.
                    self._catch_up_all()
                    while not self._closing:
                        await self._listen(conn)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                failures += 1
                wait = self._delay(failures)
                log.warning("change listener lost (%s); reconnecting in %.1f s", exc, wait)
            finally:
                self.listening.clear()
            if self._closing:
                return
            await asyncio.sleep(wait)

    def close(self) -> None:
        """Ends every open stream (they finish their response) and refuses new ones. Called when
        the server begins to shut down: a stream that stays open would hold up the shutdown."""
        self._closing = True
        for subs in list(self._subs.values()):
            for sub in list(subs):
                sub.close()

    async def aclose(self) -> None:
        self.close()
        task, self._task = self._task, None
        if task is not None:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task


def _discard(index: dict[uuid.UUID, set[Subscription]], key: uuid.UUID, sub: Subscription) -> None:
    subs = index.get(key)
    if subs is not None:
        subs.discard(sub)
        if not subs:
            del index[key]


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


def album_event(event: AlbumEvent) -> str:
    return format_event(
        "album",
        {
            "album": str(event.album_id),
            "entity": event.entity,
            "id": str(event.entity_id),
            "op": event.op,
        },
    )


def parse_last_event_id(value: str | None) -> int | None:
    if value is None:
        return None
    try:
        parsed = int(value.strip())
    except ValueError:
        return None
    return parsed if parsed >= 0 else None


async def shared_albums_of(
    sessionmaker: async_sessionmaker[AsyncSession], user_id: uuid.UUID | None
) -> set[uuid.UUID]:
    if user_id is None:
        return set()
    async with sessionmaker() as db:
        rows = await db.scalars(select(AlbumShare.album_id).where(AlbumShare.user_id == user_id))
        return set(rows)


async def others_seen(
    sessionmaker: async_sessionmaker[AsyncSession], user_id: uuid.UUID | None
) -> tuple[frozenset[uuid.UUID], bool]:
    """Whose photos this user sees in the shared library, and whether with their locations."""
    if user_id is None:
        return frozenset(), False
    async with sessionmaker() as db:
        others = frozenset(await read_others(db, user_id))
        return others, bool(others) and (await switches(db)).locations


async def event_stream(
    sessionmaker: async_sessionmaker[AsyncSession],
    hub: ChangeHub,
    library_id: uuid.UUID,
    *,
    user_id: uuid.UUID | None = None,
    last_event_id: int | None = None,
    heartbeat: float = 15.0,
) -> AsyncGenerator[str, None]:
    """The SSE body for one client. Subscribes before reading the start point, so a change that
    commits in between is either in the replay or in the queue (duplicates are skipped by number).
    With ``user_id`` the stream also watches the albums shared with that user."""
    async with hub.subscribe(library_id, user_id=user_id) as sub:
        # A stream opened before the listener is up gets one catch-up when it connects; that one
        # only refreshes what is watched and is not announced as a ``shared-reset``.
        quiet_resync = not hub.listening.is_set()
        hub.set_albums(sub, await shared_albums_of(sessionmaker, user_id))
        seen = await others_seen(sessionmaker, user_id)
        hub.set_others(sub, seen[0])
        tell_at: float | None = None  # when the next ``others`` event is due
        told_at = -OTHERS_SECONDS
        clock = asyncio.get_running_loop().time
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
            if tell_at is not None and clock() >= tell_at:
                tell_at, told_at = None, clock()
                yield format_event("others", {})
            wait = heartbeat if tell_at is None else min(heartbeat, max(0.0, tell_at - clock()))
            try:
                item = await asyncio.wait_for(sub.queue.get(), timeout=wait)
            except TimeoutError:
                if tell_at is None:
                    yield ": ping\n\n"
                continue
            if isinstance(item, Closed):
                return
            if isinstance(item, AlbumEvent):
                yield album_event(item)
                continue
            if isinstance(item, Others) or item == RESYNC:
                sub.others_queued = False
                changed = item == OTHERS
                if not changed:
                    before, seen = seen, await others_seen(sessionmaker, user_id)
                    hub.set_others(sub, seen[0])
                    # After a gap also when nothing about who is different: photos may be.
                    changed = seen != before or (item == RESYNC and bool(seen[0]))
                if changed and tell_at is None:
                    tell_at = max(clock(), told_at + OTHERS_SECONDS)
            if isinstance(item, Others):
                continue
            if isinstance(item, CatchUp) and item.resync:
                hub.set_albums(sub, await shared_albums_of(sessionmaker, user_id))
                if quiet_resync:
                    quiet_resync = False
                else:
                    yield format_event("shared-reset", {})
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
