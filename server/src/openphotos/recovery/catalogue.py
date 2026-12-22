"""What a recovery knows: the objects in the bucket, and what the newest good backup says of them.

It is kept in a small SQLite file in a temporary folder, not in memory, so a library of any size
fits. Only the tables and columns named in ``TABLES`` are taken from the backup: no sessions,
passwords, tokens or settings.
"""

import asyncio
import logging
import sqlite3
import uuid
from collections.abc import AsyncIterable, AsyncIterator, Iterable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from openphotos.backups.pg import (
    READ_SIZE,
    Connection,
    child_environment,
    describe_failure,
    drain,
    stop,
)
from openphotos.backups.restores import backup_time
from openphotos.backups.service import BucketBackup, list_bucket_backups
from openphotos.crypto.errors import CryptoError, FormatError
from openphotos.crypto.keks import KekKind
from openphotos.crypto.ophe import HEADER_LEN, Expect, Header, OpenedObject, Role
from openphotos.recovery import dump
from openphotos.recovery.bucket import Keys, read_from
from openphotos.storage.errors import InvalidRange, NotFound
from openphotos.storage.protocol import ObjectStore
from openphotos.storage.types import ByteRange

log = logging.getLogger("openphotos.recovery")

TABLES: dict[str, tuple[str, ...]] = {
    "users": ("id", "email", "display_name"),
    "libraries": ("id", "owner_id"),
    "library_keys": ("library_id", "version", "master_key_id", "wrapped_key"),
    "stored_objects": ("id", "asset_id", "role", "key", "crypto_header", "plaintext_bytes"),
    "uploads": ("object_id", "file_name"),
    "cameras": ("id", "make", "model", "lens"),
    "albums": ("id", "library_id", "name", "cover_asset_id", "created_at"),
    "album_assets": ("album_id", "asset_id", "position", "added_at"),
    "asset_metadata": ("asset_id", "gps_original"),
    "assets": (
        "id",
        "library_id",
        "sha256",
        "file_name",
        "mime",
        "kind",
        "is_raw",
        "paired_with",
        "bytes",
        "width",
        "height",
        "duration_ms",
        "taken_at_local",
        "tz_offset_min",
        "taken_at_utc",
        "taken_at_source",
        "taken_at_confidence",
        "taken_at_original",
        "taken_at_sort",
        "uploaded_at",
        "favorite",
        "trashed_at",
        "purge_requested_at",
        "gps_lat",
        "gps_lon",
        "gps_alt",
        "gps_source",
        "camera_id",
    ),
}
ESSENTIAL = frozenset({"users", "libraries", "stored_objects", "assets"})
_INDEXES = (
    "CREATE INDEX i_objects ON stored_objects (key)",
    "CREATE INDEX i_objects_asset ON stored_objects (asset_id)",
    "CREATE INDEX i_uploads ON uploads (object_id)",
    "CREATE INDEX i_assets ON assets (id)",
    "CREATE INDEX i_assets_library ON assets (library_id, id)",
    "CREATE INDEX i_assets_content ON assets (library_id, sha256)",
    "CREATE INDEX i_members ON album_assets (album_id)",
    "CREATE INDEX i_members_asset ON album_assets (asset_id)",
    "CREATE INDEX i_metadata ON asset_metadata (asset_id)",
)
_BATCH = 500


def made_at(ident: uuid.UUID) -> datetime:
    """When something in the bucket was made: our ids are UUIDv7. Anyone can put an object there
    with an id that is not, and that must not end a recovery: then it is the year 1970."""
    try:
        return backup_time(ident)
    except (ValueError, OverflowError, OSError):
        return datetime.fromtimestamp(0, UTC)


class Unreadable(Exception):  # noqa: N818 - reads as a state
    """This backup cannot be used; an older one may be."""


class Catalogue:
    """``bucket``: every object under ``o/``. ``done``: every file in the output folder. The rest
    are the tables of the backup, all values as the text the backup has."""

    def __init__(self, path: Path) -> None:
        self.db = sqlite3.connect(path, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode = OFF")
        self.db.execute("PRAGMA synchronous = OFF")
        self.db.execute("CREATE TABLE bucket (key TEXT PRIMARY KEY, id TEXT, size INTEGER)")
        self.db.execute(
            "CREATE TABLE done (object TEXT PRIMARY KEY, library TEXT, sha256 TEXT, path TEXT, "
            "bytes INTEGER)"
        )
        self.db.execute("CREATE INDEX i_done ON done (library, sha256)")
        self.db.execute("CREATE TABLE failed (object TEXT, asset TEXT, reason TEXT)")
        self.db.execute("CREATE INDEX i_failed ON failed (asset)")
        self.reset()

    def close(self) -> None:
        self.db.close()

    def rows(self, sql: str, args: Sequence[Any] = ()) -> Iterable[sqlite3.Row]:
        return self.db.execute(sql, args)

    def one(self, sql: str, args: Sequence[Any] = ()) -> sqlite3.Row | None:
        return self.db.execute(sql, args).fetchone()

    def count(self, sql: str, args: Sequence[Any] = ()) -> int:
        row = self.one(sql, args)
        return int(row[0] or 0) if row is not None else 0

    def reset(self) -> None:
        for name, columns in TABLES.items():
            self.db.execute(f"DROP TABLE IF EXISTS {name}")
            self.db.execute(f"CREATE TABLE {name} ({', '.join(f'{c} TEXT' for c in columns)})")

    async def list_bucket(self, store: ObjectStore) -> int:
        """Lists the originals. Returns how many other things are among them."""
        others = 0
        async for info in store.list("o/"):
            name = info.key.rsplit("/", 1)[-1]
            try:
                object_id = uuid.UUID(name)
            except ValueError:
                object_id = None
            if object_id is None or str(object_id) != name:
                others += 1
                continue
            self.db.execute(
                "INSERT OR REPLACE INTO bucket VALUES (?, ?, ?)", (info.key, name, info.size)
            )
        return others

    async def load(self, source: AsyncIterable[bytes]) -> None:
        """Fills the tables from the text of a backup (``recovery.dump``)."""
        seen: set[str] = set()
        insert, picks = "", []
        batch: list[tuple[str | None, ...]] = []
        role: int | None = None
        async for item in dump.tables(source):
            if isinstance(item, dump.Table):
                if batch:
                    self.db.executemany(insert, batch)
                    batch = []
                wanted = [c for c in TABLES.get(item.name, ()) if c in item.columns]
                picks = [item.columns.index(c) for c in wanted]
                marks = ", ".join("?" * len(wanted))
                insert = f"INSERT INTO {item.name} ({', '.join(wanted)}) VALUES ({marks})"  # noqa: S608
                role = item.columns.index("role") if item.name == "stored_objects" else None
                seen.add(item.name)
                continue
            if not picks or (role is not None and item[role] != Role.ORIGINAL.label):
                continue
            batch.append(tuple(item[i] for i in picks))
            if len(batch) >= _BATCH:
                self.db.executemany(insert, batch)
                batch = []
        if batch:
            self.db.executemany(insert, batch)
        if missing := ESSENTIAL - seen:
            raise ValueError(f"the backup has no {', '.join(sorted(missing))}")
        for statement in _INDEXES:
            self.db.execute(statement)


# --- Choosing and reading a backup ----------------------------------------------------------


@dataclass(slots=True)
class Reading:
    used: datetime | None = None  # when the backup that was read was made
    skipped: list[tuple[datetime, str]] = field(default_factory=list[tuple[datetime, str]])


async def _stream(proc: asyncio.subprocess.Process) -> AsyncIterator[bytes]:
    if proc.stdout is None:
        raise RuntimeError("pg_restore has no stdout pipe")
    while piece := await proc.stdout.read(READ_SIZE):
        yield piece


async def _open(store: ObjectStore, keys: Keys, backup: BucketBackup) -> AsyncIterator[bytes]:
    try:
        first = await store.get(backup.key, byte_range=ByteRange(0, HEADER_LEN - 1))
        header_bytes = b"".join([piece async for piece in first])
        header = Header.parse(header_bytes)
    except (FormatError, InvalidRange):
        raise Unreadable("it is damaged") from None
    system_key = keys.system(header.kek_version)
    if system_key is None or header.kek_kind is not KekKind.SYSTEM:
        raise Unreadable("the key that opens it is not in the bucket")
    try:
        expect = Expect.for_kek(system_key, role=Role.DB_BACKUP, object_id=backup.id)
        opened = OpenedObject(header_bytes, system_key, expect)
    except CryptoError:
        raise Unreadable("it is damaged") from None
    return opened.decrypt_stream(
        read_from(store, backup.key, HEADER_LEN, backup.bytes), source_has_header=False
    )


async def _read(
    store: ObjectStore,
    keys: Keys,
    backup: BucketBackup,
    pg_restore: Sequence[str],
    catalogue: Catalogue,
) -> None:
    plaintext = await _open(store, keys, backup)
    proc = await asyncio.create_subprocess_exec(
        *pg_restore,
        "--format=custom",
        "--data-only",
        "--no-owner",
        "--no-privileges",
        "--file=-",
        *(f"--table={name}" for name in TABLES),
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        env=child_environment(Connection({}, "")),
    )
    errors = asyncio.ensure_future(drain(proc.stderr))

    async def feed() -> None:
        if proc.stdin is None:
            raise RuntimeError("pg_restore has no stdin pipe")
        try:
            async for piece in plaintext:
                proc.stdin.write(piece)
                await proc.stdin.drain()
            proc.stdin.close()
            await proc.stdin.wait_closed()
        except (BrokenPipeError, ConnectionResetError):
            pass  # it has stopped reading; its exit code says why
        except BaseException:
            await stop(proc)  # or it would wait for the rest for ever
            raise

    feeder = asyncio.ensure_future(feed())
    unusable: ValueError | None = None
    try:
        try:
            await catalogue.load(_stream(proc))
        except ValueError as exc:
            unusable = exc
            await stop(proc)
        try:
            await feeder
        except CryptoError:
            raise Unreadable("it is damaged") from None
        if unusable is not None:
            raise Unreadable(f"its content is not as expected ({unusable})")
        code = await proc.wait()
        if code != 0:
            raise Unreadable(describe_failure("pg_restore", code, await errors))
    finally:
        await stop(proc)
        feeder.cancel()
        await asyncio.gather(feeder, errors, return_exceptions=True)


async def read_newest_backup(
    store: ObjectStore, keys: Keys, pg_restore: Sequence[str], catalogue: Catalogue
) -> Reading:
    """Fills ``catalogue`` from the newest backup that is good. A damaged one is skipped and
    named. A lost connection is not that: ``StorageError`` is raised, not an older backup used."""
    reading = Reading()
    for backup in await list_bucket_backups(store):
        made = made_at(backup.id)
        try:
            await _read(store, keys, backup, pg_restore, catalogue)
        except NotFound:  # the live server has just pruned it
            catalogue.reset()
            continue
        except Unreadable as exc:
            log.warning("the backup of %s was skipped: %s", made.isoformat(), exc)
            reading.skipped.append((made, str(exc)))
            catalogue.reset()
            continue
        reading.used = made
        _add_keys(keys, catalogue)
        break
    return reading


def _add_keys(keys: Keys, catalogue: Catalogue) -> None:
    """The backup has the wrapped library keys too: a second copy, should one in ``keys/`` be
    lost or damaged."""
    for row in catalogue.rows(
        "SELECT library_id, version, wrapped_key FROM library_keys "
        "WHERE master_key_id = ? AND wrapped_key IS NOT NULL",
        (rf"\x{keys.master.key_id_hex}",),
    ):
        keys.add(
            KekKind.LIBRARY,
            uuid.UUID(row["library_id"]),
            int(row["version"]),
            bytes.fromhex(row["wrapped_key"][2:]),
        )
