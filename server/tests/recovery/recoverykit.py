"""A bucket with encrypted photos and, if wanted, a database backup, made without a database. The
"dump" is the text ``pg_restore`` would print, and ``PASS_THROUGH`` stands in for the tool; the real
one is used in tests/auth/test_recover_db.py."""

import hashlib
import sys
import uuid
from collections.abc import AsyncIterator
from pathlib import Path

from openphotos import ids
from openphotos.backups.service import backup_key
from openphotos.crypto.keks import Kek, KekKind, wrap_kek
from openphotos.crypto.master import MasterKey
from openphotos.crypto.ophe import Role
from openphotos.crypto.store import EncryptedStore
from openphotos.keys.envelopes import Envelope, InstanceMarker, put_marker
from openphotos.recovery.service import Recovery, Summary
from openphotos.storage import MemoryStore, StorageUnavailable
from openphotos.storage.types import ByteRange
from openphotos.uploads.service import object_key

PASS_THROUGH = (
    sys.executable,
    "-c",
    "import shutil, sys; shutil.copyfileobj(sys.stdin.buffer, sys.stdout.buffer)",
)
WHEN = "2024-07-14 18:30:05"
_last = uuid.UUID(int=0)


def uuid7() -> uuid.UUID:
    """In the order they are made, also within a millisecond, where the real ones are not."""
    global _last
    made = ids.uuid7()
    while made <= _last:
        made = ids.uuid7()
    _last = made
    return made


class Store(MemoryStore):
    """Breaks connections on request, and remembers what was asked of it."""

    def __init__(self) -> None:
        super().__init__()
        self.break_after: int | None = None  # bytes until a connection breaks
        self.offline = False
        self.offline_after: int | None = None  # successful reads of originals until then
        self.reads: list[str] = []
        self.frozen = False

    async def get(self, key: str, *, byte_range: ByteRange | None = None) -> AsyncIterator[bytes]:
        if key.startswith("o/"):
            if self.offline_after is not None and len(self.reads) >= self.offline_after:
                self.offline = True
            if self.offline:
                raise StorageUnavailable("down")
            self.reads.append(key)
        source = await super().get(key, byte_range=byte_range)
        return source if self.break_after is None else self._breaking(source, self.break_after)

    async def _breaking(self, source: AsyncIterator[bytes], after: int) -> AsyncIterator[bytes]:
        sent = 0
        async for piece in source:
            yield piece[: after - sent]
            sent += len(piece)
            if sent >= after:
                raise StorageUnavailable("connection reset")

    def snapshot(self) -> dict[str, bytes]:
        return {key: data for key, (data, _) in self._objects.items()}

    def damage(self, key: str, at: int) -> None:
        data, info = self._objects[key]
        self._objects[key] = (data[:at] + bytes([data[at] ^ 1]) + data[at + 1 :], info)

    def remove(self, key: str) -> None:
        del self._objects[key]


def _copy(value: object) -> str:
    if value is None:
        return r"\N"
    if isinstance(value, bool):
        return "t" if value else "f"
    text = rf"\x{value.hex()}" if isinstance(value, bytes) else str(value)
    for char, escaped in (("\\", "\\\\"), ("\t", r"\t"), ("\n", r"\n"), ("\r", r"\r")):
        text = text.replace(char, escaped)
    return text


class Library:
    def __init__(self, bucket: "Bucket", name: str) -> None:
        self.bucket = bucket
        self.id, self.owner = uuid7(), uuid7()
        self.version = 1
        self.keks: dict[int, Kek] = {}
        bucket.add(
            "users", id=self.owner, email=f"{len(bucket.libraries)}@x.test", display_name=name
        )
        bucket.add("libraries", id=self.id, owner_id=self.owner)
        bucket.libraries.append(self)

    async def rotate(self) -> None:
        """A key for new files; the first call makes the first one."""
        self.version = len(self.keks) + 1
        kek = Kek.generate(KekKind.LIBRARY, self.id, self.version)
        self.keks[self.version] = kek
        wrapped = await self.bucket.envelope(kek)
        self.bucket.add(
            "library_keys",
            library_id=self.id,
            version=self.version,
            master_key_id=self.bucket.master.key_id,
            wrapped_key=wrapped,
        )

    async def put(self, data: bytes) -> tuple[uuid.UUID, bytes]:
        object_id = uuid7()
        stored = await EncryptedStore(self.bucket.store).put(
            object_key(object_id),
            data,
            kek=self.keks[self.version],
            role=Role.ORIGINAL,
            object_id=object_id,
        )
        return object_id, stored.header

    async def photo(self, data: bytes, name: str, *, known: bool = True, **more: object) -> str:
        """An uploaded photo. Returns its bucket key. ``known=False``: after the backup."""
        object_id, header = await self.put(data)
        key = object_key(object_id)
        if known:
            asset = more.pop("id", None) or uuid7()
            self.bucket.add(
                "stored_objects",
                id=object_id,
                asset_id=asset,
                role="original",
                key=key,
                crypto_header=header,
                plaintext_bytes=len(data),
            )
            row: dict[str, object] = {
                "id": asset,
                "library_id": self.id,
                "sha256": hashlib.sha256(data).hexdigest(),
                "file_name": name,
                "mime": "image/jpeg",
                "kind": "photo",
                "is_raw": False,
                "bytes": len(data),
                "taken_at_local": WHEN,
                "tz_offset_min": 120,
                "taken_at_utc": "2024-07-14 16:30:05+00",
                "taken_at_source": "exif",
                "taken_at_confidence": "high",
                "taken_at_sort": WHEN,
                "uploaded_at": "2024-08-01 10:00:00.25+00",
                "favorite": False,
            }
            self.bucket.add("assets", **(row | more))
        return key


class Bucket:
    def __init__(self) -> None:
        self.store = Store()
        self.master, self.kit = MasterKey.generate()
        self.instance = uuid7()
        self.libraries: list[Library] = []
        self.tables: dict[str, list[dict[str, object]]] = {}
        self.system = Kek.generate(KekKind.SYSTEM, self.instance, 1)

    def add(self, table: str, **row: object) -> None:
        self.tables.setdefault(table, []).append(row)

    async def set_up(self) -> None:
        await put_marker(self.store, InstanceMarker(self.instance, self.master.key_id_hex))
        await self.envelope(self.system)

    async def envelope(self, kek: Kek) -> bytes:
        wrapped = wrap_kek(self.master, kek, instance_id=self.instance)
        copy = Envelope(
            kek.kind, self.instance, kek.owner_id, kek.version, self.master.key_id_hex, wrapped
        )
        await self.store.put(copy.key, copy.to_bytes())
        return wrapped

    async def library(self, name: str) -> Library:
        library = Library(self, name)
        await library.rotate()
        return library

    def dump(self) -> str:
        out = ["--\n-- PostgreSQL database dump\n--\n\nSET statement_timeout = 0;\n"]
        for name in ("users", "libraries", "stored_objects", "assets"):
            self.tables.setdefault(name, [])
        for name, rows in self.tables.items():
            columns = list(dict.fromkeys(c for row in rows for c in row)) or ["id"]
            out.append(f"COPY public.{name} ({', '.join(columns)}) FROM stdin;")
            out += ["\t".join(_copy(row.get(c)) for c in columns) for row in rows]
            out.append("\\.\n\n")
        return "\n".join(out)

    async def back_up(self, text: str | None = None) -> str:
        backup_id = uuid7()
        await EncryptedStore(self.store).put(
            backup_key(backup_id),
            (self.dump() if text is None else text).encode(),
            kek=self.system,
            role=Role.DB_BACKUP,
            object_id=backup_id,
        )
        return backup_key(backup_id)

    async def recover(self, out: Path, *, kit: str | None = None, jobs: int = 1) -> Summary:
        master = MasterKey.from_kit(kit or self.kit)
        before = self.store.snapshot()
        said: list[str] = []
        recovery = Recovery(
            self.store, master, out, pg_restore=lambda: PASS_THROUGH, jobs=jobs, say=said.append
        )
        try:
            return await recovery.run()
        finally:
            assert self.store.snapshot() == before, "recovery changed the bucket"
            assert self.kit not in "\n".join(said)


def files(out: Path) -> dict[str, bytes]:
    """The recovered files, without what recovery writes itself."""
    return {
        path: data
        for path, data in everything(out).items()
        if not path.endswith((".json", ".xmp", ".txt"))
    }


def everything(out: Path) -> dict[str, bytes]:
    return {
        p.relative_to(out).as_posix(): p.read_bytes()
        for p in sorted(out.rglob("*"))
        if p.is_file() and ".openphotos-recover" not in p.parts
    }
