"""Extra map archives in the user's bucket: ``maps/<name>.pmtiles`` and ``maps/manifest.json``.

Storage choice (documented in server/README.md "Maps"): archives are stored as they are,
**not encrypted**. The no-plaintext rule protects what users put into the library (originals,
derivatives, key material); a map extract is public OpenStreetMap data, identical for everyone,
and holds nothing about the library. Leaving it plain keeps ranged reads cheap (a map pan is
dozens of small reads) and lets the file be replaced or inspected with ordinary tools
(``pmtiles show``). It also means the bucket needs no keys to serve the map. The manifest is
plain JSON for the same reason. Which areas an owner downloaded is visible to the bucket provider,
as the sizes and counts of photo objects are; the object names carry nothing else.

Names are versioned: ``<label>-<8 random hex>``. A name is never bound to different bytes, so the
URL ``/api/maps/<name>.pmtiles`` can be cached forever.

The manifest is read-modify-written without a lock. One operator runs the CLI or the owner's API
call at a time; two at once can lose one change (the object of the loser stays in the bucket and
``openphotos maps add`` of the same file simply makes a new name).
"""

import hashlib
import html
import json
import logging
import re
import secrets
from collections.abc import AsyncIterator, Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import anyio
from anyio import to_thread

from openphotos.maps import pmtiles as pm
from openphotos.storage.errors import NotFound, StorageError
from openphotos.storage.protocol import ObjectStore
from openphotos.storage.types import ByteRange

log = logging.getLogger("openphotos.maps")

MAPS_PREFIX = "maps/"
MANIFEST_KEY = "maps/manifest.json"
MANIFEST_VERSION = 1
CONTENT_TYPE = "application/octet-stream"
DEFAULT_ATTRIBUTION = "© OpenStreetMap contributors"
CHUNK_BYTES = 4 * 1024 * 1024
MAX_MANIFEST_BYTES = 1024 * 1024
RESERVED_LABELS = frozenset({"world", "manifest", "style"})

NAME_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
MAX_NAME_CHARS = 63


class MapsError(Exception):
    """A failure the operator can act on. ``code`` is stable; ``str()`` is the explanation."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def archive_key(name: str) -> str:
    return f"{MAPS_PREFIX}{name}.pmtiles"


def is_valid_name(name: str) -> bool:
    return len(name) <= MAX_NAME_CHARS and NAME_RE.fullmatch(name) is not None


def slugify(label: str) -> str:
    """A name part from free text: lowercase ASCII words joined with hyphens, at most 40 chars."""
    slug = re.sub(r"[^a-z0-9]+", "-", label.lower()).strip("-")[:40].strip("-")
    return slug or "map"


# --- Manifest ---------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ArchiveRecord:
    name: str
    label: str
    size: int
    sha256: str
    min_zoom: int
    max_zoom: int
    bounds: tuple[float, float, float, float]
    attribution: str
    source: str  # where it came from, without credentials or query string
    added_at: datetime

    def to_json(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "label": self.label,
            "size": self.size,
            "sha256": self.sha256,
            "minZoom": self.min_zoom,
            "maxZoom": self.max_zoom,
            "bounds": list(self.bounds),
            "attribution": self.attribution,
            "source": self.source,
            "addedAt": self.added_at.isoformat(),
        }

    @classmethod
    def from_json(cls, raw: dict[str, Any]) -> "ArchiveRecord":
        w, s, e, n = (float(v) for v in raw["bounds"])
        name = str(raw["name"])
        if not is_valid_name(name):
            raise ValueError("bad archive name")
        return cls(
            name=name,
            label=str(raw["label"]),
            size=int(raw["size"]),
            sha256=str(raw["sha256"]),
            min_zoom=int(raw["minZoom"]),
            max_zoom=int(raw["maxZoom"]),
            bounds=(w, s, e, n),
            attribution=str(raw["attribution"]),
            source=str(raw["source"]),
            added_at=datetime.fromisoformat(str(raw["addedAt"])),
        )


@dataclass(slots=True)
class Manifest:
    active: str | None = None  # the extract drawn over the world basemap, or None
    archives: dict[str, ArchiveRecord] = field(default_factory=lambda: {})

    def to_bytes(self) -> bytes:
        doc = {
            "version": MANIFEST_VERSION,
            "active": self.active,
            "archives": [a.to_json() for a in sorted(self.archives.values(), key=_by_added)],
        }
        return json.dumps(doc, indent=2, sort_keys=True).encode() + b"\n"

    @classmethod
    def from_bytes(cls, raw: bytes) -> "Manifest":
        try:
            doc = json.loads(raw)
            if doc["version"] != MANIFEST_VERSION:
                raise MapsError(
                    "manifest_unreadable",
                    f"maps/manifest.json is version {doc['version']}; this server reads "
                    f"version {MANIFEST_VERSION}. Upgrade OpenPhotos.",
                )
            records = [ArchiveRecord.from_json(a) for a in doc["archives"]]
            active = doc["active"]
            if active is not None and not isinstance(active, str):
                raise TypeError("active")
        except (ValueError, KeyError, TypeError, AttributeError):
            raise MapsError(
                "manifest_unreadable",
                "maps/manifest.json in the bucket is damaged. Nothing was changed; fix or delete "
                "that object (the archives next to it are not affected) and try again.",
            ) from None
        manifest = cls(active=active, archives={r.name: r for r in records})
        if manifest.active not in (None, *manifest.archives):
            manifest.active = None
        return manifest


def _by_added(r: ArchiveRecord) -> tuple[datetime, str]:
    return r.added_at, r.name


async def _read_all(store: ObjectStore, key: str, limit: int) -> bytes:
    out = bytearray()
    async for chunk in await store.get(key):
        out += chunk
        if len(out) > limit:
            raise MapsError("manifest_unreadable", f"{key} is unexpectedly large.")
    return bytes(out)


async def load_manifest(store: ObjectStore) -> Manifest:
    try:
        raw = await _read_all(store, MANIFEST_KEY, MAX_MANIFEST_BYTES)
    except NotFound:
        return Manifest()
    return Manifest.from_bytes(raw)


async def save_manifest(store: ObjectStore, manifest: Manifest) -> None:
    await store.put(MANIFEST_KEY, manifest.to_bytes(), content_type="application/json")


# --- Reading and validating an archive in the bucket ------------------------------------------


async def read_range(store: ObjectStore, key: str, start: int, length: int) -> bytes:
    out = bytearray()
    async for chunk in await store.get(key, byte_range=ByteRange(start, start + length - 1)):
        out += chunk
    return bytes(out)


async def validate_in_store(store: ObjectStore, key: str, size: int) -> pm.ArchiveInfo:
    """``pm.validate_archive`` against an object in the bucket, with ranged reads only."""
    if size < pm.HEADER_BYTES:
        raise pm.InvalidPMTiles("The file is too short to be a PMTiles archive.")
    head = await read_range(store, key, 0, pm.HEADER_BYTES)
    h = pm.parse_header(head)
    regions: dict[int, bytes] = {0: head}
    for offset, length, cap in (
        (h.root_offset, h.root_length, pm.MAX_DIRECTORY_BYTES),
        (h.metadata_offset, h.metadata_length, pm.MAX_METADATA_BYTES),
    ):
        # Out-of-bounds or oversized sections are reported by validate_archive; do not fetch them.
        if 0 < length <= cap and offset + length <= size:
            regions[offset] = await read_range(store, key, offset, length)

    def read(offset: int, length: int) -> bytes:
        return regions.get(offset, b"")[:length]

    return pm.validate_archive(read, size)


def validate_file(path: Path) -> pm.ArchiveInfo:
    size = path.stat().st_size
    with path.open("rb") as f:

        def read(offset: int, length: int) -> bytes:
            f.seek(offset)
            return f.read(length)

        return pm.validate_archive(read, size)


# --- Sources ----------------------------------------------------------------------------------


@dataclass(slots=True)
class Source:
    chunks: AsyncIterator[bytes]
    size: int | None
    origin: str  # recorded in the manifest: a file name or a URL without query and credentials
    label: str  # default label, from the file name
    close: Callable[[], None] = lambda: None


def _clean_origin(url: str) -> str:
    p = urlsplit(url)
    host = p.hostname or ""
    if p.port:
        host += f":{p.port}"
    return f"{p.scheme}://{host}{p.path}"


async def _file_chunks(path: Path) -> AsyncIterator[bytes]:
    async with await anyio.open_file(path, "rb") as f:
        while chunk := await f.read(CHUNK_BYTES):
            yield chunk


def file_source(path: Path) -> Source:
    try:
        size = path.stat().st_size
    except OSError as exc:
        raise MapsError("source_unreadable", f"Cannot read {path}: {exc.strerror}.") from None
    if not path.is_file():
        raise MapsError("source_unreadable", f"{path} is not a file.")
    return Source(_file_chunks(path), size, path.name, path.stem)


def url_source(url: str, *, timeout: float = 60.0) -> Source:
    """Stream a PMTiles file over HTTP(S). Nothing is written to local disk."""
    import urllib.error
    import urllib.request

    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise MapsError("source_unreadable", "The address must start with http:// or https://.")
    request = urllib.request.Request(url, headers={"User-Agent": "openphotos-maps/1"})  # noqa: S310
    try:
        response = urllib.request.urlopen(request, timeout=timeout)  # noqa: S310 - http(s) only
    except urllib.error.HTTPError as exc:
        raise MapsError(
            "download_failed", f"The server answered {exc.code} {exc.reason}."
        ) from None
    except (urllib.error.URLError, OSError, ValueError) as exc:
        reason = getattr(exc, "reason", exc)
        raise MapsError("download_failed", f"Cannot download {parts.hostname}: {reason}.") from None
    length = response.headers.get("Content-Length")
    size = int(length) if length and length.isdigit() else None

    async def chunks() -> AsyncIterator[bytes]:
        while True:
            try:
                chunk: bytes = await to_thread.run_sync(response.read, CHUNK_BYTES)
            except OSError as exc:
                raise MapsError("download_failed", f"The download broke off: {exc}.") from None
            if not chunk:
                return
            yield chunk

    stem = parts.path.rsplit("/", 1)[-1].removesuffix(".pmtiles")
    return Source(chunks(), size, _clean_origin(url), stem or parts.hostname, response.close)


# --- Adding, removing, activating -------------------------------------------------------------

_TAGS = re.compile(r"<[^>]*>")


def plain_attribution(metadata: Mapping[str, object]) -> str:
    """The attribution from an archive's metadata as plain text, or the OpenStreetMap default.

    Tilesets carry HTML here (``<a href=...>&copy; OpenStreetMap</a>``). The text is all that is
    kept: the client shows it as text, so nothing in a downloaded file can inject markup.
    """
    raw = metadata.get("attribution")
    if isinstance(raw, str):
        text = " ".join(html.unescape(_TAGS.sub(" ", raw)).split())[:200]
        if text:
            return text
    return DEFAULT_ATTRIBUTION


async def _prefix(
    chunks: AsyncIterator[bytes], size: int | None
) -> tuple[bytes, AsyncIterator[bytes]]:
    """Read until the 127-byte header is in hand and check it before anything is uploaded."""
    held = bytearray()
    async for chunk in chunks:
        held += chunk
        if len(held) >= pm.HEADER_BYTES:
            break
    try:
        if size is not None and size < pm.HEADER_BYTES:
            raise pm.InvalidPMTiles("The file is too short to be a PMTiles archive.")
        header = pm.parse_header(bytes(held[: pm.HEADER_BYTES]))
        if size is not None and header.end() > size:
            raise pm.InvalidPMTiles(
                "The file is shorter than its header says (an incomplete download?)."
            )
    except pm.InvalidPMTiles as exc:
        raise MapsError("not_pmtiles", str(exc)) from None

    async def rest() -> AsyncIterator[bytes]:
        yield bytes(held)
        async for chunk in chunks:
            yield chunk

    return bytes(held), rest()


async def add_archive(
    store: ObjectStore,
    source: Source,
    *,
    label: str | None = None,
    attribution: str | None = None,
    activate: bool = True,
    progress: Callable[[int, int | None], None] | None = None,
) -> ArchiveRecord:
    """Check, upload and register one PMTiles archive. Returns the new record.

    The header is checked before the upload starts, the whole structure (root directory and
    metadata, by ranged reads) after it; an object that fails is deleted again.
    """
    label = (label or source.label).strip()
    slug = slugify(label)
    if slug in RESERVED_LABELS:
        raise MapsError("invalid_name", f"{slug!r} is reserved; choose another --name.")
    manifest = await load_manifest(store)  # fail early on a damaged manifest, before uploading
    try:
        _, chunks = await _prefix(source.chunks, source.size)
    except BaseException:
        source.close()
        raise
    name = f"{slug}-{secrets.token_hex(4)}"
    key = archive_key(name)
    digest = hashlib.sha256()
    total = 0

    async def counted() -> AsyncIterator[bytes]:
        nonlocal total
        async for chunk in chunks:
            digest.update(chunk)
            total += len(chunk)
            if progress is not None:
                progress(total, source.size)
            yield chunk

    try:
        try:
            info = await store.put(key, counted(), size=source.size, content_type=CONTENT_TYPE)
        except StorageError as exc:
            raise MapsError("upload_failed", f"Uploading to the bucket failed: {exc}") from None
        finally:
            source.close()
        if info.size != total:
            raise MapsError("upload_failed", "The bucket stored a different number of bytes.")
        try:
            archive = await validate_in_store(store, key, total)
        except pm.InvalidPMTiles as exc:
            raise MapsError("not_pmtiles", str(exc)) from None
        record = ArchiveRecord(
            name=name,
            label=label,
            size=total,
            sha256=digest.hexdigest(),
            min_zoom=archive.header.min_zoom,
            max_zoom=archive.header.max_zoom,
            bounds=archive.header.bounds,
            attribution=(attribution or "").strip()[:200] or plain_attribution(archive.metadata),
            source=source.origin,
            added_at=datetime.now(UTC).replace(microsecond=0),
        )
        manifest.archives[name] = record
        if activate:
            manifest.active = name
        await save_manifest(store, manifest)
    except BaseException:
        with anyio.CancelScope(shield=True):
            await store.delete([key])
        raise
    return record


async def remove_archive(store: ObjectStore, name: str) -> ArchiveRecord:
    manifest = await load_manifest(store)
    record = manifest.archives.pop(name, None)
    if record is None:
        raise MapsError("unknown_archive", f"No archive named {name!r}. See: openphotos maps list")
    if manifest.active == name:
        manifest.active = None
    # Manifest first: a failure between the two steps leaves an unlisted object (harmless) and
    # never a listed archive without a file.
    await save_manifest(store, manifest)
    await store.delete([archive_key(name)])
    return record


async def set_active(store: ObjectStore, name: str | None) -> Manifest:
    manifest = await load_manifest(store)
    if name is not None and name not in manifest.archives:
        raise MapsError("unknown_archive", f"No archive named {name!r}. See: openphotos maps list")
    manifest.active = name
    await save_manifest(store, manifest)
    return manifest


__all__ = [
    "ArchiveRecord",
    "Manifest",
    "MapsError",
    "Source",
    "add_archive",
    "archive_key",
    "file_source",
    "is_valid_name",
    "load_manifest",
    "remove_archive",
    "set_active",
    "url_source",
]
