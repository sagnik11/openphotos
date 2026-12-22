"""``openphotos recover``: every original, decrypted and checked, into a folder (OP-065).

It needs the bucket and the recovery kit. No database, and nothing in the bucket is changed.

1. Open the keys under ``keys/`` with the kit (``recovery.bucket``).
2. Read the newest good database backup, if there is one, for names, dates and albums
   (``recovery.catalogue``).
3. Fetch the originals the backup knows, and compare each with its SHA-256.
4. Fetch the others: uploaded after the backup, or all of them without one. They are named by their
   hash. One that turns out to be a file from step 3 that was missing or damaged takes its place.
5. Write the sidecars, the albums and the report. Each person's folder has the layout of an export
   (``openphotos.export``).

A file that fails its check is never written under its name, and never ends the run: it is in the
report. What does end it is what would make every further file fail too: no connection, no access, a
full disk. The next run goes on from there (``recovery.output``).
"""

import asyncio
import contextlib
import errno
import hashlib
import json
import logging
import os
import shutil
import sqlite3
import tempfile
import time
import uuid
from collections.abc import Awaitable, Callable, Iterable, Iterator, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

from openphotos.crypto.errors import CryptoError, FormatError
from openphotos.crypto.keks import KekKind
from openphotos.crypto.master import MasterKey
from openphotos.crypto.ophe import HEADER_LEN, Expect, Header, OpenedObject, Role
from openphotos.db.models import Asset
from openphotos.export import sidecars
from openphotos.export.names import Names
from openphotos.export.service import Member, in_order
from openphotos.recovery import content
from openphotos.recovery.bucket import Keys, ReadOnlyStore, load_keys, read_from
from openphotos.recovery.catalogue import Catalogue, Reading, made_at, read_newest_backup
from openphotos.recovery.output import REPORT, Output
from openphotos.storage.errors import InvalidRange, NotFound, PermissionDenied, StorageError
from openphotos.storage.protocol import ObjectStore
from openphotos.storage.types import ByteRange

log = logging.getLogger("openphotos.recovery")

WRITE_SIZE = 1024 * 1024
DEFAULT_JOBS = 4
PROGRESS_SECONDS = 10.0
LOST_AFTER = 3  # downloads in a row that got nowhere, each after many tries: the connection is gone

MISSING = "it is not in the bucket"
MISSING_TRASHED = "it is not in the bucket (it was in the trash, so it was probably deleted since)"
DAMAGED = "it is damaged: its content fails the check"
NO_KEY = "the key that opens it is not in the bucket"
NO_KEY_OR_DAMAGED = "it is damaged, or the key that opens it is not in the bucket"
OFFLINE = "it could not be downloaded; run the same command again"


class Stop(Exception):  # noqa: N818 - reads as a state
    """Going on makes no sense now. ``code`` is machine-readable."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


class _Failed(Exception):  # noqa: N818
    """One file cannot be recovered; the message says why."""


@dataclass(slots=True)
class Summary:
    backup: Reading
    recovered: int = 0  # files in the folder, from this run and earlier ones
    bytes: int = 0
    earlier: int = 0  # of these, from earlier runs
    unnamed: int = 0  # of these, unknown to the backup
    trashed: int = 0  # of these, in the trash
    deleted: int = 0  # left out: deleted for good in OpenPhotos
    others: int = 0  # things under o/ that are not originals
    problems: int = 0
    damaged_keys: list[str] = field(default_factory=list[str])

    @property
    def complete(self) -> bool:
        """Nothing is missing that is known to have been there."""
        return self.problems == 0 and not (self.backup.skipped and self.backup.used is None)


def size_text(n: int) -> str:
    if n < 1000:
        return f"{n} bytes"
    value, unit = n / 1000, "KB"
    for larger in ("MB", "GB", "TB"):
        if value < 1000:
            break
        value, unit = value / 1000, larger
    return f"{value:.1f} {unit}"


def _files(n: int) -> str:
    return "1 file" if n == 1 else f"{n:,} files"


def _moment(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value) if value else None


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


def _asset(row: sqlite3.Row) -> Asset:
    """The row as the sidecars want it. Never added to a session."""

    def number(name: str) -> int | None:
        return int(row[name]) if row[name] is not None else None

    def real(name: str) -> float | None:
        return float(row[name]) if row[name] is not None else None

    original = row["taken_at_original"]
    return Asset(
        id=uuid.UUID(row["id"]),
        library_id=uuid.UUID(row["library_id"]),
        sha256=row["sha256"],
        file_name=row["file_name"],
        mime=row["mime"],
        kind=row["kind"],
        is_raw=row["is_raw"] == "t",
        bytes=int(row["bytes"]),
        width=number("width"),
        height=number("height"),
        duration_ms=number("duration_ms"),
        taken_at_local=_moment(row["taken_at_local"]),
        tz_offset_min=number("tz_offset_min"),
        taken_at_utc=_moment(row["taken_at_utc"]),
        taken_at_source=row["taken_at_source"],
        taken_at_confidence=row["taken_at_confidence"],
        taken_at_original=json.loads(original) if original else None,
        uploaded_at=_moment(row["uploaded_at"]),
        favorite=row["favorite"] == "t",
        gps_lat=real("gps_lat"),
        gps_lon=real("gps_lon"),
        gps_alt=real("gps_alt"),
        gps_source=row["gps_source"],
    )


# The photos of the backup, each with the file it became, if it did.
_PHOTOS = """
FROM assets a LEFT JOIN done d ON d.object = (
    SELECT object FROM done WHERE library = a.library_id AND sha256 = a.sha256
    ORDER BY object LIMIT 1)
"""
# Without those that were deleted for good.
_FILES = f"{_PHOTOS} WHERE a.purge_requested_at IS NULL"
_UNKNOWN = "b.key NOT IN (SELECT key FROM stored_objects WHERE asset_id IS NOT NULL)"
# A file that no photo of the backup is.
_UNNAMED = """
FROM done d WHERE NOT EXISTS (
    SELECT 1 FROM assets a WHERE a.library_id = d.library AND a.sha256 = d.sha256)
"""


class Recovery:
    def __init__(
        self,
        store: ObjectStore,
        master: MasterKey,
        out: Path,
        *,
        pg_restore: Callable[[], Sequence[str]],
        jobs: int = DEFAULT_JOBS,
        say: Callable[[str], None] = print,
    ) -> None:
        self._store = ReadOnlyStore(store)
        self._master = master
        self._root = out
        self._pg_restore = pg_restore
        self._jobs = jobs
        self._say = say
        self._lock = asyncio.Lock()
        self._lost = 0
        self._told = 0.0
        self._files_done = 0
        self._bytes_done = 0

    async def run(self) -> Summary:
        with tempfile.TemporaryDirectory(prefix="openphotos-", ignore_cleanup_errors=True) as temp:
            self._catalogue = Catalogue(Path(temp) / "catalogue.db")
            self._out = Output(self._root, self._catalogue)
            try:
                earlier = self._out.open()
                return await self._run(earlier)
            except PermissionDenied:
                raise Stop(
                    "access_denied",
                    "The bucket refuses these credentials. Check the access key, the secret and "
                    "the bucket name.",
                ) from None
            except StorageError as exc:
                raise Stop(
                    "connection_lost",
                    f"The bucket does not answer ({type(exc).__name__}). Check the internet "
                    f"connection and the endpoint, then run the same command again: it goes on "
                    f"where it stopped.",
                ) from None
            except sqlite3.OperationalError as exc:
                raise Stop(
                    "temp_failed", f"The temporary folder {temp} cannot be used ({exc})."
                ) from None
            except OSError as exc:
                if exc.errno in (errno.ENOSPC, errno.EDQUOT):
                    raise Stop(
                        "disk_full",
                        "The disk is full. Make room, then run the same command again: it goes on "
                        "where it stopped.",
                    ) from None
                raise Stop(
                    "output_failed", f"Writing to the folder failed ({exc.strerror})."
                ) from None
            finally:
                self._out.close()
                self._catalogue.close()

    async def _run(self, earlier: int) -> Summary:
        say, catalogue = self._say, self._catalogue
        self._keys: Keys = await load_keys(self._store, self._master)
        say("The recovery kit opens this bucket.")
        backup = await self._read_backup()
        others = await catalogue.list_bucket(self._store)
        files, size = self._to_do()
        if earlier:
            say(f"From an earlier run: {_files(earlier)}.")
        say(f"To download: {_files(files)}, {size_text(size)}.")
        free = shutil.disk_usage(self._root).free
        if free < size:
            say(
                f"WARNING: the disk has only {size_text(free)} free. It will stop when it is full; "
                f"you can then make room and run the same command again."
            )
        self._total = files, size
        await self._each(self._known_items(), self._recover_known)
        await self._each(
            catalogue.rows(f"SELECT b.key, b.id, b.size FROM bucket b WHERE {_UNKNOWN}"),  # noqa: S608
            self._recover_unknown,
        )
        if backup.used is not None:
            say("Writing names, dates and albums.")
            self._write_exports()
        summary = self._summary(backup, earlier, others)
        self._out.write(REPORT, (line.encode() + b"\r\n" for line in self._report(summary)))
        return summary

    async def _read_backup(self) -> Reading:
        async for _ in self._store.list("backups/", page_size=1):
            self._say("Reading the newest database backup.")
            return await read_newest_backup(
                self._store, self._keys, self._pg_restore(), self._catalogue
            )
        return Reading()

    def _to_do(self) -> tuple[int, int]:
        row = self._catalogue.one(
            "SELECT count(*), sum(b.size) FROM bucket b "
            "WHERE NOT EXISTS (SELECT 1 FROM done WHERE object = b.id) AND NOT EXISTS ("
            "SELECT 1 FROM stored_objects s JOIN assets a ON a.id = s.asset_id "
            "WHERE s.key = b.key AND a.purge_requested_at IS NOT NULL)"
        )
        return (int(row[0]), int(row[1] or 0)) if row is not None else (0, 0)

    # --- Downloading ------------------------------------------------------------------------

    async def _each(
        self, items: Iterable[sqlite3.Row], work: Callable[[sqlite3.Row], Awaitable[None]]
    ) -> None:
        """``work`` for every item, ``jobs`` at a time. The first ``Stop`` ends the others."""
        running: set[asyncio.Future[None]] = set()
        try:
            for item in items:
                if len(running) >= self._jobs:
                    finished, running = await asyncio.wait(
                        running, return_when=asyncio.FIRST_COMPLETED
                    )
                    for task in finished:
                        task.result()
                running.add(asyncio.ensure_future(work(item)))
            while running:
                finished, running = await asyncio.wait(running, return_when=asyncio.FIRST_COMPLETED)
                for task in finished:
                    task.result()
        finally:
            for task in running:
                task.cancel()
            await asyncio.gather(*running, return_exceptions=True)

    def _known_items(self) -> Iterable[sqlite3.Row]:
        """The photos of the backup, without those deleted for good. The bucket's copy first, should
        there be two objects for one photo."""
        return self._catalogue.rows(
            "SELECT a.id AS asset, a.library_id, a.sha256, a.file_name, a.taken_at_local, "
            "a.taken_at_utc, a.uploaded_at, a.trashed_at, s.id AS object, s.key, s.crypto_header, "
            "s.plaintext_bytes, b.size "
            "FROM assets a LEFT JOIN stored_objects s ON s.asset_id = a.id "
            "LEFT JOIN bucket b ON b.key = s.key WHERE a.purge_requested_at IS NULL "
            "ORDER BY a.id, b.size IS NULL"
        )

    def _has(self, library: str, sha256: str) -> sqlite3.Row | None:
        return self._catalogue.one(
            "SELECT path, bytes FROM done WHERE library = ? AND sha256 = ? LIMIT 1",
            (library, sha256),
        )

    def _fail(self, object_id: str | None, asset: str | None, reason: str) -> None:
        self._catalogue.db.execute(
            "INSERT INTO failed VALUES (?, ?, ?)", (object_id, asset, reason)
        )

    async def _recover_known(self, row: sqlite3.Row) -> None:
        library, sha256 = row["library_id"], row["sha256"]
        if self._has(library, sha256) is not None:
            return
        if row["size"] is None:
            reason = MISSING if row["trashed_at"] is None else MISSING_TRASHED
            self._fail(row["object"], row["asset"], reason)
            return
        object_id = uuid.UUID(row["object"])
        partial = self._out.partial(object_id)
        try:
            header = bytes.fromhex(row["crypto_header"][2:])
            _, found, size = await self._fetch(
                row["key"], object_id, row["size"], header, int(row["plaintext_bytes"]), library
            )
            if found != sha256:
                raise _Failed(DAMAGED)
            local = _moment(row["taken_at_local"])
            when = _moment(row["taken_at_utc"]) or local or _moment(row["uploaded_at"])
            month = f"{local:%Y-%m}" if local else "no date"
            kind = "photos" if row["trashed_at"] is None else "trash"
            folder = f"{self._folder(library)}/{kind}/{month}"
            await self._place(
                partial, object_id, library, found, size, folder, row["file_name"], when
            )
        except _Failed as exc:
            self._fail(row["object"], row["asset"], str(exc))
        finally:
            partial.unlink(missing_ok=True)

    async def _recover_unknown(self, row: sqlite3.Row) -> None:
        object_id = uuid.UUID(row["id"])
        if self._catalogue.one("SELECT 1 FROM done WHERE object = ?", (row["id"],)) is not None:
            return
        partial = self._out.partial(object_id)
        try:
            library, sha256, size = await self._fetch(row["key"], object_id, row["size"])
            stored = made_at(object_id)
            photo = self._catalogue.one(
                "SELECT file_name, taken_at_local, taken_at_utc, trashed_at, purge_requested_at "
                "FROM assets WHERE library_id = ? AND sha256 = ?",
                (library, sha256),
            )
            if photo is not None and photo["purge_requested_at"] is not None:
                return
            if photo is not None:
                local, utc = _moment(photo["taken_at_local"]), _moment(photo["taken_at_utc"])
                name = photo["file_name"]
            else:
                taken = await content.taken(partial, size, stored)
                local, utc = (taken.local, taken.utc) if taken is not None else (None, None)
                name = await self._name(partial, object_id, sha256)
            month = f"{local:%Y-%m}" if local else "no date"
            kind = "trash" if photo is not None and photo["trashed_at"] else "photos"
            folder = f"{self._folder(library)}/{kind}/{month}"
            await self._place(
                partial, object_id, library, sha256, size, folder, name, utc or local or stored
            )
        except _Failed as exc:
            self._fail(row["id"], None, str(exc))
        finally:
            partial.unlink(missing_ok=True)

    async def _name(self, partial: Path, object_id: uuid.UUID, sha256: str) -> str:
        """The name from the upload, if the backup was made while that ran; else the hash."""
        upload = self._catalogue.one(
            "SELECT file_name FROM uploads WHERE object_id = ?", (str(object_id),)
        )
        if upload is not None and upload["file_name"]:
            return upload["file_name"]
        return f"{sha256[:16]}.{await asyncio.to_thread(content.extension, partial)}"

    async def _place(
        self,
        partial: Path,
        object_id: uuid.UUID,
        library: str,
        sha256: str,
        size: int,
        folder: str,
        name: str,
        when: datetime | None,
    ) -> None:
        moment = _aware(when) if when is not None else datetime.now(UTC)
        async with self._lock:
            # Two objects may have the same content (uploaded twice at once). One file is enough.
            twin = self._has(library, sha256)
            path = (
                twin["path"]
                if twin is not None
                else await asyncio.to_thread(self._out.place, partial, folder, name, sha256, moment)
            )
            self._out.finish(object_id, library, sha256, size, path)
        self._files_done += 1

    def _progress(self, wrote: int) -> None:
        self._bytes_done += wrote
        if time.monotonic() - self._told < PROGRESS_SECONDS:
            return
        self._told = time.monotonic()
        files, size = self._total
        self._say(
            f"{self._files_done:,} of {files:,} files, {size_text(self._bytes_done)} of "
            f"{size_text(size)}"
        )

    async def _fetch(
        self,
        key: str,
        object_id: uuid.UUID,
        size: int,
        header_bytes: bytes | None = None,
        plaintext_bytes: int | None = None,
        library: str | None = None,
    ) -> tuple[str, str, int]:
        """Downloads, decrypts and checks one original into its partial file. Returns the library,
        the SHA-256 and the length. The header comes from the backup when it has one: then even an
        object whose own header is damaged opens."""
        no_key = NO_KEY if header_bytes is not None else NO_KEY_OR_DAMAGED
        try:
            if header_bytes is None:
                source = await self._store.get(key, byte_range=ByteRange(0, HEADER_LEN - 1))
                header_bytes = b"".join([piece async for piece in source])
            header = Header.parse(header_bytes)
            owner = str(header.owner_id)
            if header.kek_kind is not KekKind.LIBRARY or library not in (None, owner):
                raise _Failed(DAMAGED)
            kek = self._keys.library(header.owner_id, header.kek_version)
            if kek is None:
                raise _Failed(no_key)
            expect = Expect.for_kek(kek, role=Role.ORIGINAL, object_id=object_id)
            opened = OpenedObject(header_bytes, kek, expect)
            stream = opened.decrypt_stream(
                read_from(self._store, key, HEADER_LEN, size),
                plaintext_len=plaintext_bytes,
                source_has_header=False,
            )
            sha256, length = await _save(stream, self._out.partial(object_id), self._progress)
        except (CryptoError, FormatError, InvalidRange):
            raise _Failed(DAMAGED) from None
        except NotFound:
            raise _Failed(MISSING) from None
        except PermissionDenied:
            raise
        except StorageError as exc:
            log.warning("%s could not be downloaded: %s", key, type(exc).__name__)
            self._lost += 1
            if self._lost >= LOST_AFTER:
                raise
            raise _Failed(OFFLINE) from None
        self._lost = 0
        return owner, sha256, length

    # --- What the backup knows --------------------------------------------------------------

    def _folder(self, library: str) -> str:
        """The person's name, or part of the library's id without a backup."""
        row = self._catalogue.one(
            "SELECT u.display_name, u.email FROM libraries l JOIN users u ON u.id = l.owner_id "
            "WHERE l.id = ?",
            (library,),
        )
        name = (row["display_name"] or row["email"]) if row is not None else None
        return self._out.folder(library, name or f"library {library[-8:]}")

    def _write_exports(self) -> None:
        libraries = [r["id"] for r in self._catalogue.rows("SELECT id FROM libraries ORDER BY id")]
        for library in libraries:
            used = self._catalogue.one(
                "SELECT 1 FROM done WHERE library = ? UNION ALL "
                "SELECT 1 FROM albums WHERE library_id = ? LIMIT 1",
                (library, library),
            )
            if used is None:
                continue
            folder = self._folder(library)
            self._write_sidecars(library, folder)
            albums = self._write_albums(library, folder)
            self._write_manifest(library, folder, albums)

    def _write_sidecars(self, library: str, folder: str) -> None:
        rows = self._catalogue.rows(
            f"SELECT a.*, d.path AS path {_FILES} AND a.library_id = ? AND d.path IS NOT NULL "  # noqa: S608
            "ORDER BY a.id",
            (library,),
        )
        for row in rows:
            asset = _asset(row)
            camera = self._catalogue.one(
                "SELECT make, model, lens FROM cameras WHERE id = ?", (row["camera_id"],)
            )
            partner = self._catalogue.one(
                "SELECT file_name, sha256 FROM assets WHERE id = ? AND trashed_at IS NULL "
                "AND purge_requested_at IS NULL",
                (row["paired_with"],),
            )
            position = self._catalogue.one(
                "SELECT gps_original FROM asset_metadata WHERE asset_id = ?", (row["id"],)
            )
            original = position["gps_original"] if position is not None else None
            about = sidecars.photo(
                asset,
                camera=dict(camera) if camera is not None else None,
                location_original=json.loads(original) if original else None,
                paired_with=(
                    {"fileName": partner["file_name"], "sha256": partner["sha256"]}
                    if partner is not None
                    else None
                ),
                albums=[
                    {"id": r["id"], "name": r["name"]}
                    for r in self._catalogue.rows(
                        "SELECT l.id, l.name FROM album_assets m "
                        "JOIN albums l ON l.id = m.album_id "
                        "WHERE m.asset_id = ? AND l.library_id = ? ORDER BY lower(l.name), l.id",
                        (row["id"], library),
                    )
                ],
            )
            self._out.write(f"{row['path']}.json", [sidecars.to_json(about)])
            self._out.write(f"{row['path']}.xmp", [sidecars.xmp(asset)])

    def _write_albums(self, library: str, folder: str) -> int:
        self._out.clear_albums(folder)
        names = Names()
        count = 0
        for album in self._catalogue.rows(
            "SELECT * FROM albums WHERE library_id = ? ORDER BY lower(name), id", (library,)
        ):
            rows = {
                uuid.UUID(row["id"]): row
                for row in self._catalogue.rows(
                    "SELECT a.id, a.library_id, a.sha256, a.taken_at_sort, d.path, m.position, "  # noqa: S608
                    "m.added_at, a.trashed_at IS NULL AND a.purge_requested_at IS NULL AS live "
                    f"{_PHOTOS} JOIN album_assets m ON m.asset_id = a.id WHERE m.album_id = ?",
                    (album["id"],),
                )
            }
            members = in_order(_member(row, library) for row in rows.values())
            own = [(m, rows[m.asset_id]) for m in members if m.own]
            cover = next((r["sha256"] for _, r in own if r["id"] == album["cover_asset_id"]), None)
            about = {
                "format": "openphotos-album",
                "version": sidecars.VERSION,
                "id": album["id"],
                "name": album["name"],
                "createdAt": sidecars.iso(_moment(album["created_at"])),
                "cover": cover,
                "photosInAlbum": len(own),
                "photosOfOthers": sum(r["live"] for r in rows.values()) - len(own),
                "photos": [
                    {
                        "path": row["path"].removeprefix(f"{folder}/"),
                        "sha256": row["sha256"],
                        "position": format(m.position, "f") if m.position is not None else None,
                        "addedAt": sidecars.iso(m.added_at),
                        "tie": m.tie,
                    }
                    for m, row in own
                    if row["path"] is not None
                ],
            }
            path = names.take("albums", album["name"], ".json")
            self._out.write(f"{folder}/{path}", [sidecars.to_json(about)])
            count += 1
        return count

    def _write_manifest(self, library: str, folder: str, albums: int) -> None:
        """Like the export's. Written piece by piece: it names every file."""
        missing = [
            row["file_name"]
            for row in self._catalogue.rows(
                f"SELECT a.file_name {_FILES} AND a.library_id = ? AND a.trashed_at IS NULL "  # noqa: S608
                "AND d.path IS NULL ORDER BY a.id",
                (library,),
            )
        ]
        today = datetime.now(UTC).date()
        head = {
            "format": "openphotos-export",
            "version": sidecars.VERSION,
            "exportId": library,
            "started": today.isoformat(),
            "part": 1,
            "parts": 1,
            "albums": albums,
            "missing": missing,
            "leftOutDamaged": 0,
        }

        def pieces() -> Iterator[bytes]:
            yield sidecars.to_json(head).rstrip(b"}\n") + b',\n  "photos": ['
            before = b"\n    "
            for row in self._catalogue.rows(
                # An earlier run, with an older backup, may have put a photo here that is in the
                # trash by now. Its file stays, but an import must not bring it back.
                "SELECT DISTINCT path, sha256, bytes FROM done d WHERE library = ? AND NOT EXISTS ("
                "SELECT 1 FROM assets a WHERE a.library_id = d.library AND a.sha256 = d.sha256 "
                "AND (a.trashed_at IS NOT NULL OR a.purge_requested_at IS NOT NULL)) ORDER BY path",
                (library,),
            ):
                path = row["path"].removeprefix(f"{folder}/")
                if path.startswith("trash/"):  # and one that was taken out of it since
                    continue
                entry = {"path": path, "sha256": row["sha256"], "bytes": row["bytes"]}
                yield before + json.dumps(entry, ensure_ascii=False).encode()
                before = b",\n    "
            yield b"\n  ]\n}\n"

        self._out.write(f"{folder}/openphotos-export.json", pieces())
        self._out.write(f"{folder}/README.txt", [sidecars.readme(started=today, part=1, parts=1)])

    # --- The report -------------------------------------------------------------------------

    def _summary(self, backup: Reading, earlier: int, others: int) -> Summary:
        catalogue = self._catalogue
        row = catalogue.one(
            "SELECT count(*), sum(bytes) FROM (SELECT DISTINCT path, bytes FROM done)"
        )
        summary = Summary(backup, earlier=earlier, others=others)
        if row is not None:
            summary.recovered, summary.bytes = int(row[0]), int(row[1] or 0)
        summary.trashed = catalogue.count(
            f"SELECT count(*) {_FILES} AND a.trashed_at IS NOT NULL AND d.path LIKE '%/trash/%'"  # noqa: S608
        )
        summary.unnamed = catalogue.count(f"SELECT count(DISTINCT d.path) {_UNNAMED}")  # noqa: S608
        summary.deleted = catalogue.count(
            "SELECT count(*) FROM assets WHERE purge_requested_at IS NOT NULL"
        )
        summary.damaged_keys = list(self._keys.damaged)
        summary.problems = sum(1 for _ in self._problems())
        return summary

    def _problems(self) -> Iterator[str]:
        """One line for each file that is known of and not in the folder."""
        for row in self._catalogue.rows(
            "SELECT a.file_name, a.taken_at_local, a.library_id, "  # noqa: S608
            "(SELECT reason FROM failed WHERE asset = a.id ORDER BY rowid LIMIT 1) AS reason "
            f"{_FILES} AND d.path IS NULL ORDER BY a.library_id, a.id"
        ):
            taken = _moment(row["taken_at_local"])
            when = f", taken {taken:%Y-%m-%d}" if taken else ""
            name = _printable(row["file_name"])
            yield (
                f"{name}{when}, of {self._folder(row['library_id'])}: {row['reason'] or MISSING}"
            )
        for row in self._catalogue.rows(
            "SELECT object, reason FROM failed WHERE asset IS NULL ORDER BY object"
        ):
            stored = made_at(uuid.UUID(row["object"]))
            yield (
                f"a file without a known name, uploaded {stored:%Y-%m-%d} "
                f"(object {row['object']}): {row['reason']}"
            )

    def problems(self) -> Iterator[str]:
        return self._problems()

    def _report(self, summary: Summary) -> Iterator[str]:
        yield "OpenPhotos recovery report"
        yield "=========================="
        yield f"Finished on {datetime.now(UTC):%Y-%m-%d at %H:%M} UTC."
        yield ""
        yield from summary_lines(summary)
        yield ""
        if summary.problems:
            yield "What could not be recovered, and why:"
            yield from (f"  - {line}" for line in self._problems())
            yield ""
        yield "The files are not encrypted any more. Keep this folder somewhere safe."
        yield "Nothing in the bucket was changed. You can run the same command again at any time:"
        yield "it only fetches what is not here yet. The folder .openphotos-recover is its memory;"
        yield "delete it when you are done."


def _printable(name: str) -> str:
    return "".join(ch if ch.isprintable() else "?" for ch in name)


def _member(row: sqlite3.Row, library: str) -> Member:
    return Member(
        asset_id=uuid.UUID(row["id"]),
        position=Decimal(row["position"]) if row["position"] is not None else None,
        added_at=datetime.fromisoformat(row["added_at"]),
        taken=datetime.fromisoformat(row["taken_at_sort"]),
        own=row["live"] == 1 and row["library_id"] == library,
    )


async def _save(stream: Any, partial: Path, progress: Callable[[int], None]) -> tuple[str, int]:
    """Writes the stream, a megabyte at a time, and makes sure it is on the disk."""
    digest = hashlib.sha256()
    length = 0
    buffer = bytearray()
    with partial.open("wb") as handle:

        def flush(data: bytes) -> None:
            digest.update(data)
            handle.write(data)

        def finish() -> None:
            handle.flush()
            os.fsync(handle.fileno())

        try:
            async for piece in stream:
                buffer += piece
                length += len(piece)
                if len(buffer) >= WRITE_SIZE:
                    await asyncio.to_thread(flush, bytes(buffer))
                    progress(len(buffer))
                    buffer.clear()
        finally:
            with contextlib.suppress(Exception):
                await stream.aclose()
        await asyncio.to_thread(flush, bytes(buffer))
        progress(len(buffer))
        await asyncio.to_thread(finish)
    return digest.hexdigest(), length


def summary_lines(summary: Summary) -> Iterator[str]:
    """What happened, for the screen and the report."""
    backup = summary.backup
    if backup.used is not None:
        yield (
            f"Names, dates and albums come from the database backup of "
            f"{backup.used:%Y-%m-%d %H:%M} UTC."
        )
    elif backup.skipped:
        yield "NAMES AND ALBUMS ARE NOT RESTORED: there are database backups, but none can be read."
    else:
        yield "Names and albums are not restored: there is no database backup in the bucket."
    if backup.used is None:
        yield "The files are named by their content, in a folder for the month the camera noted."
        yield "Without a backup nobody can tell if files are missing from the bucket. Files that"
        yield "were in the trash are among the others."
    for made, why in backup.skipped:
        yield f"The backup of {made:%Y-%m-%d %H:%M} UTC was skipped: {why}."
    for key in summary.damaged_keys:
        yield f"A key in the bucket is damaged: {key}."
    yield ""
    earlier = f", {summary.earlier:,} of them by an earlier run" if summary.earlier else ""
    total = f"{_files(summary.recovered)}, {size_text(summary.bytes)}"
    yield f"Recovered and checked: {total}{earlier}."
    if summary.trashed:
        yield f"  {summary.trashed:,} of them were in the trash; they are in a folder of their own."
    if summary.unnamed and backup.used is not None:
        yield (
            f"  {summary.unnamed:,} of them are not in that backup, most likely because they were "
            f"uploaded later."
        )
        yield "  They have no sidecar and most have no name."
    if summary.deleted:
        yield f"Left out, because they were deleted for good in OpenPhotos: {summary.deleted:,}."
    if summary.others:
        yield f"Left out, because they are not from OpenPhotos: {summary.others:,} objects."
    if summary.problems:
        yield f"NOT RECOVERED: {_files(summary.problems)}."
    elif backup.used is not None:
        yield "Nothing is missing."


__all__ = ["DEFAULT_JOBS", "REPORT", "Recovery", "Stop", "Summary", "summary_lines"]
