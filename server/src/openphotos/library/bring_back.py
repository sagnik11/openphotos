"""Originals in the bucket that no row knows become photos again (OP-072).

After an older copy of the database was put back, the photos uploaded since are in the bucket only
(``library.orphans`` counts them). The owner starts a run in Admin > Storage; nothing happens by
itself. A run lists those originals with the rules of the orphan sweep and takes them one by one:

1. The header names the library, the object and the key. The file is read once from start to end:
   every chunk is authenticated, and the SHA-256 is computed. Nothing is kept but the first bytes,
   which say what type of file it is.
2. ``uploads.service.finalize`` creates the photo for the object that is already there and queues
   the work every upload gets. The photo also goes into an album of its library, "Recovered on
   <date>": the person sees what came back, and nobody else sees whose photos they were.

The names, albums, favorites and corrected dates are in the lost rows and do not come back.

The bucket is only read (``ReadOnlyStore``), also for a file that stays where it is: one the
library has already (a second copy, also when that photo is in the trash), one that is damaged,
and one whose library, key or type is not known. These are counted by reason.

A file and the run's progress are one transaction, so after a crash the run goes on with the next
file. The run is one ``settings`` row; ``jobs.bring_back`` runs it.
"""

import asyncio
import hashlib
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import asdict, dataclass, field, fields
from datetime import UTC, datetime, timedelta
from typing import Any, cast

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from openphotos.crypto.errors import CryptoError, FormatError
from openphotos.crypto.keks import Kek, KekKind
from openphotos.crypto.ophe import HEADER_LEN, Expect, Header, OpenedObject, Role
from openphotos.db.models import Album, Asset, Job, Library, Setting, Upload
from openphotos.ids import uuid7
from openphotos.jobs import queue
from openphotos.jobs.stages import STAGE_BRING_BACK
from openphotos.keys.errors import KeyLifecycleError
from openphotos.keys.keyring import KEYSTORE_AUTH_FAILED, Keyring, is_key_state_error
from openphotos.keys.repo import S_BRING_BACK
from openphotos.keys.sql import SqlKeyRepository
from openphotos.library import albums, orphans
from openphotos.recovery import content
from openphotos.recovery.bucket import ReadOnlyStore, read_from
from openphotos.recovery.catalogue import made_at
from openphotos.storage.errors import InvalidRange, NotFound
from openphotos.storage.protocol import ObjectStore
from openphotos.storage.types import ByteRange
from openphotos.uploads import service as uploads
from openphotos.uploads.media import EXTENSIONS, MediaType

LOCK_ID = 7_160_072  # pg_advisory_xact_lock: one start at a time

# What became of a file: the names of the counters in ``Run``.
ADDED = "added"
DUPLICATE = "duplicate"  # the library has the photo: a second copy
DAMAGED = "damaged"  # or not a file of ours
UNKNOWN_LIBRARY = "unknown_library"
UNKNOWN_KEY = "unknown_key"
UNKNOWN_TYPE = "unknown_type"

Pause = Callable[[], Awaitable[None]]  # called for every chunk while a file is read


@dataclass(slots=True)
class Run:
    id: str
    started_at: str
    finished_at: str | None = None
    after: str = ""  # the last key that was dealt with; the run goes in the order of the keys
    found: int = 0
    found_bytes: int = 0
    handled: int = 0
    handled_bytes: int = 0
    added: int = 0
    duplicate: int = 0
    damaged: int = 0
    unknown_library: int = 0
    unknown_key: int = 0
    unknown_type: int = 0
    albums: dict[str, str] = field(default_factory=dict[str, str])  # library id: album id


@dataclass(frozen=True, slots=True)
class Held:
    key: str
    size: int


@dataclass(frozen=True, slots=True)
class _File:
    """An original that was read and checked."""

    library_id: uuid.UUID
    owner_id: uuid.UUID
    object_id: uuid.UUID
    key_version: int
    header: bytes
    sha256: str
    bytes: int
    extension: str
    media: MediaType


class _Again(Exception):  # noqa: N818 - reads as a state
    """Undo this file's transaction and look again."""


# --- The run ----------------------------------------------------------------------------------


def _parse(raw: Any) -> Run | None:
    if not isinstance(raw, dict):
        return None
    known = {f.name for f in fields(Run)}
    return Run(**{k: v for k, v in cast(dict[str, Any], raw).items() if k in known})


async def current(db: AsyncSession) -> Run | None:
    """The run that is going on, or the last one."""
    return _parse(await SqlKeyRepository(db).get_setting(S_BRING_BACK))


async def has_job(db: AsyncSession) -> bool:
    """Whether a worker has the run, or will. Without one, an unfinished run has stopped: its job
    failed too often."""
    query = select(Job.id).where(
        Job.stage == STAGE_BRING_BACK, Job.status.in_(("queued", "running"))
    )
    return await db.scalar(query.limit(1)) is not None


async def enqueue(db: AsyncSession) -> None:
    oldest = select(Library.id).order_by(Library.created_at, Library.id).limit(1)
    library_id = await db.scalar(oldest)
    if library_id is not None:
        await queue.enqueue(
            db, library_id=library_id, stage=STAGE_BRING_BACK, priority=queue.PRIORITY_BACKFILL
        )


async def start(db: AsyncSession, *, actor_id: uuid.UUID | None) -> bool:
    """Starts a run, or lets one that has stopped go on where it was. False, and nothing happens,
    while one is going on. Does not commit."""
    await db.execute(select(func.pg_advisory_xact_lock(LOCK_ID)))
    run = await current(db)
    if run is not None and run.finished_at is None:
        if await has_job(db):
            return False
    else:
        run = Run(id=str(uuid.uuid4()), started_at=datetime.now(UTC).isoformat())
        await SqlKeyRepository(db).set_setting(S_BRING_BACK, asdict(run), actor_id=actor_id)
    await enqueue(db)
    return True


async def _locked(db: AsyncSession, run: Run) -> Run:
    """``run`` as it is stored, locked. Raises if another worker has gone on with it."""
    query = select(Setting.value).where(Setting.key == S_BRING_BACK).with_for_update()
    stored = _parse(await db.scalar(query))
    if stored is None or (stored.id, stored.after) != (run.id, run.after):
        raise RuntimeError("another worker is bringing the files back")
    return stored


async def _save(db: AsyncSession, run: Run) -> None:
    await SqlKeyRepository(db).set_setting(S_BRING_BACK, asdict(run))


async def save_found(db: AsyncSession, run: Run, todo: list[Held]) -> Run:
    """What there is to do, for the progress on the page. Commits."""
    stored = await _locked(db, run)
    stored.found = stored.handled + len(todo)
    stored.found_bytes = stored.handled_bytes + sum(h.size for h in todo)
    await _save(db, stored)
    await db.commit()
    return stored


async def finish(db: AsyncSession, store: ObjectStore, run: Run, *, grace: timedelta) -> None:
    """Counts again what is left, for the owner, and ends the run. The last commit is the
    caller's."""
    report = await orphans.sweep_orphans(db, ReadOnlyStore(store), grace=grace, dry_run=True)
    await orphans.record(db, report)
    stored = await _locked(db, run)
    stored.finished_at = datetime.now(UTC).isoformat()
    await _save(db, stored)


# --- The files --------------------------------------------------------------------------------


async def held_files(
    db: AsyncSession, store: ObjectStore, *, after: str, grace: timedelta
) -> list[Held]:
    """The originals the orphan sweep would count, from the key ``after`` on, by key."""
    cutoff = datetime.now(UTC) - max(grace, orphans.MIN_GRACE)
    found: list[Held] = []
    cursor: str | None = None
    while True:
        page = await store.list_page(orphans.ORIGINALS, cursor=cursor, limit=orphans.PAGE)
        old = [o for o in page.items if o.last_modified <= cutoff and o.key > after]
        known = await orphans.referenced_keys(db, [o.key for o in old])
        await db.rollback()  # do not sit in a transaction while the bucket is slow
        found += [Held(o.key, o.size) for o in old if o.key not in known]
        cursor = page.next_cursor
        if cursor is None:
            return sorted(found, key=lambda h: h.key)


async def _library_kek(
    db: AsyncSession, keyring: Keyring, library_id: uuid.UUID, version: int
) -> Kek | None:
    """None: this server has no such key. Raises when no key can be used right now."""
    try:
        return await keyring.library_kek(SqlKeyRepository(db), library_id, version)
    except KeyLifecycleError as exc:
        this_key = exc.code in ("key_missing", "key_retired", KEYSTORE_AUTH_FAILED)
        if not this_key or is_key_state_error(exc, keyring.status):
            raise
        return None


async def _read(
    db: AsyncSession, store: ObjectStore, keyring: Keyring, held: Held, pause: Pause
) -> _File | str | None:
    """The file, or why it stays where it is. None: it is not in the bucket any more."""
    try:
        object_id = uuid.UUID(held.key.rpartition("/")[2])
        if uploads.object_key(object_id) != held.key:
            return DAMAGED
        source = await store.get(held.key, byte_range=ByteRange(0, HEADER_LEN - 1))
        header_bytes = b"".join([piece async for piece in source])
        header = Header.parse(header_bytes)
    except NotFound:
        return None
    except (ValueError, CryptoError, FormatError, InvalidRange):
        return DAMAGED
    if (header.role, header.kek_kind) != (Role.ORIGINAL, KekKind.LIBRARY):
        return DAMAGED
    owner_id = await db.scalar(select(Library.owner_id).where(Library.id == header.owner_id))
    if owner_id is None:
        await db.rollback()
        return UNKNOWN_LIBRARY
    kek = await _library_kek(db, keyring, header.owner_id, header.kek_version)
    await db.rollback()  # reading a long video takes minutes
    if kek is None:
        return UNKNOWN_KEY

    digest, length, start = hashlib.sha256(), 0, bytearray()
    try:
        expect = Expect.for_kek(kek, role=Role.ORIGINAL, object_id=object_id)
        opened = OpenedObject(header_bytes, kek, expect)
        async for piece in opened.decrypt_stream(
            read_from(store, held.key, HEADER_LEN, held.size), source_has_header=False
        ):
            digest.update(piece)
            length += len(piece)
            if len(start) < content.START_BYTES:
                start += piece[: content.START_BYTES - len(start)]
            await pause()
    except NotFound:
        return None
    except (CryptoError, FormatError, InvalidRange):
        return DAMAGED
    extension = await asyncio.to_thread(content.extension_of, bytes(start))
    media = EXTENSIONS.get(extension)
    if media is None:
        return UNKNOWN_TYPE
    return _File(
        library_id=header.owner_id,
        owner_id=owner_id,
        object_id=object_id,
        key_version=header.kek_version,
        header=header_bytes,
        sha256=digest.hexdigest(),
        bytes=length,
        extension=extension,
        media=media,
    )


async def _album(db: AsyncSession, run: Run, file: _File) -> uuid.UUID:
    """The run's album in the library of ``file``; a new one if the person has deleted it."""
    ident = run.albums.get(str(file.library_id))
    if ident is not None:
        album = await albums.get_album(db, file.library_id, uuid.UUID(ident))
        if album is not None:
            return album.id
    name = f"Recovered on {run.started_at[:10]}"
    album = Album(id=uuid7(), library_id=file.library_id, name=name, created_by=file.owner_id)
    db.add(album)
    await db.flush()
    run.albums[str(file.library_id)] = str(album.id)
    return album.id


async def _add(db: AsyncSession, run: Run, held: Held, file: _File, *, part_size: int) -> str:
    """The photo and its place in the album, in the caller's transaction."""
    there = select(Asset.id).where(Asset.library_id == file.library_id, Asset.sha256 == file.sha256)
    # Asked first: to ``finalize``, a file the library has is a person adding it again, and it
    # would take the photo out of the trash.
    if await db.scalar(there) is not None:
        return DUPLICATE
    stored_at = made_at(file.object_id)
    # ``finalize`` works on an upload; this one is never saved.
    upload = Upload(
        library_id=file.library_id,
        user_id=file.owner_id,
        file_name=f"recovered-{stored_at:%Y-%m-%d}-{file.sha256[:8]}.{file.extension}",
        bytes=file.bytes,
        state="uploading",
        mime=file.media.mime,
        kind=file.media.kind,
        is_raw=file.media.is_raw,
        object_id=file.object_id,
        object_key=held.key,
        crypto_header=file.header,
        library_key_version=file.key_version,
        part_size=part_size,
        part_count=1,
        bucket_layout=uploads.LAYOUT_AS_SENT,
    )
    outcome = await uploads.finalize(db, upload, file.sha256, now=datetime.now(UTC))
    if outcome.duplicate or outcome.asset_id is None:  # uploaded at this very moment
        raise _Again
    await db.execute(
        update(Asset).where(Asset.id == outcome.asset_id).values(uploaded_at=stored_at)
    )
    album_id = await _album(db, run, file)
    await albums.add_assets(db, file.library_id, album_id, [outcome.asset_id])
    return ADDED


async def bring_back_one(
    db: AsyncSession,
    store: ObjectStore,
    keyring: Keyring,
    run: Run,
    held: Held,
    *,
    pause: Pause,
    part_size: int,
) -> Run:
    """Deals with one file. Commits the photo together with the run's progress."""
    file = await _read(db, ReadOnlyStore(store), keyring, held, pause)
    while True:
        after = await _locked(db, run)
        try:
            if file is None:
                after.found -= 1
                after.found_bytes -= held.size
            else:
                result = (
                    file
                    if isinstance(file, str)
                    else await _add(db, after, held, file, part_size=part_size)
                )
                setattr(after, result, getattr(after, result) + 1)
                after.handled += 1
                after.handled_bytes += held.size
        except _Again:
            await db.rollback()
            continue
        after.after = held.key
        await _save(db, after)
        await db.commit()
        return after
