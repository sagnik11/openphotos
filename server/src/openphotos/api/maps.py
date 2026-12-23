"""Map tiles, style and glyphs, served from this server only (OP-044).

Member routes (any signed-in user; nothing here is public, owner decision Q20):

* ``GET /api/maps``                           what the client needs: style, archives, credit
* ``GET /api/maps/style.json``                the MapLibre style (``?lang=de``, ``?theme=dark``)
* ``GET|HEAD /api/maps/{name}.pmtiles``       byte ranges of one archive (``Accept-Ranges``, 206)
* ``GET /api/maps/fonts/{fontstack}/{range}.pbf``  glyphs

Owner routes: ``GET /api/admin/maps`` (archives, sizes, sources, the active one) and
``PUT /api/admin/maps/active``. Adding and removing archives is the CLI (``openphotos maps``).

Why a range proxy and not ``/tiles/{z}/{x}/{y}``: the PMTiles reader in the browser does the
directory walk itself with a few ranged reads, caches directories, and needs no tile decoding,
decompression or Hilbert-curve code here. The server stays a dumb, fast byte server that treats a
file on disk and an object in the bucket alike, and it works with any valid PMTiles file, whatever
its compression or tile type. A tile endpoint would mean a second implementation of the format on
the hot path, and one request per tile instead of cacheable ranges of a file that never changes.

Archive URLs carry the version (``world-870e8846``, ``europe-3f9a1c2e``): an archive is immutable,
so its responses are ``private, max-age=31536000, immutable`` with a strong ``ETag``. The style
and the archive list revalidate, because the active extract can change.
"""

import hashlib
import logging
import time
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Annotated, Any, Literal

import anyio
from fastapi import APIRouter, Depends, Query, Request, Response
from fastapi.responses import JSONResponse
from pydantic import Field

from openphotos.api.errors import api_error, error_responses
from openphotos.api.keys import get_store
from openphotos.api.schemas import ApiModel, RequestModel
from openphotos.auth.audit import audit
from openphotos.auth.deps import CurrentPrincipal, Db, Owner
from openphotos.config import Settings
from openphotos.maps import registry, style
from openphotos.maps.bundled import Bundled, load_bundled
from openphotos.maps.registry import ArchiveRecord, Manifest, MapsError
from openphotos.media.delivery import (
    SECURITY_HEADERS,
    DecryptedStream,
    Span,
    Unsatisfiable,
    etag_matches,
    parse_range,
)
from openphotos.storage.errors import NotFound, StorageError, StorageUnavailable
from openphotos.storage.protocol import ObjectStore
from openphotos.storage.types import ByteRange

log = logging.getLogger("openphotos.api.maps")

router = APIRouter(prefix="/maps", tags=["maps"], responses=error_responses(401))
admin_router = APIRouter(prefix="/admin/maps", tags=["maps"], responses=error_responses(401, 403))

ONE_YEAR = 31_536_000
CACHE_IMMUTABLE = f"private, max-age={ONE_YEAR}, immutable"
CACHE_REVALIDATE = "private, no-cache"
MANIFEST_TTL_S = 15.0
READ_CHUNK = 256 * 1024
OSM_ATTRIBUTION_URL = "https://www.openstreetmap.org/copyright"

Store = Annotated[ObjectStore | None, Depends(get_store)]


class MapsRuntime:
    """Per-process state: the bundled archive and a short-lived copy of the bucket manifest."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._bundled: Bundled | None = None
        self._loaded = False
        self._manifest: Manifest | None = None
        self._manifest_at = 0.0

    @property
    def bundled(self) -> Bundled | None:
        if not self._loaded:
            self._bundled = load_bundled(self._settings.maps_dir)
            self._loaded = True
        return self._bundled

    @property
    def maps_dir(self) -> Path:
        return self._settings.maps_dir

    def invalidate(self) -> None:
        self._manifest = None

    async def manifest(self, store: ObjectStore | None) -> Manifest:
        """The bucket's manifest (empty without a bucket). A bucket that cannot be read right now
        gives the last good copy, else an empty one: the bundled map keeps working."""
        if store is None:
            return Manifest()
        now = time.monotonic()
        if self._manifest is not None and now - self._manifest_at < MANIFEST_TTL_S:
            return self._manifest
        try:
            self._manifest = await registry.load_manifest(store)
            self._manifest_at = now
        except (StorageError, MapsError) as exc:
            log.warning("cannot read maps/manifest.json: %s", type(exc).__name__)
            if self._manifest is None:
                return Manifest()
        return self._manifest


def get_maps(request: Request) -> MapsRuntime:
    return request.app.state.maps


Maps = Annotated[MapsRuntime, Depends(get_maps)]


def _base_headers(extra: dict[str, str] | None = None) -> dict[str, str]:
    return {**SECURITY_HEADERS, **(extra or {})}


def _origin(request: Request) -> str:
    return str(request.base_url).rstrip("/")


# --- Archive info -----------------------------------------------------------------------------


class ArchiveInfo(ApiModel):
    name: str
    label: str
    url: str  # path of the PMTiles file on this server
    bundled: bool
    min_zoom: int
    max_zoom: int
    bounds: list[float]  # west, south, east, north
    size_bytes: int
    attribution: str  # plain text


class Attribution(ApiModel):
    text: str  # "© OpenStreetMap contributors": show it on the map
    url: str
    license: str  # of the map data: ODbL-1.0


class MapsInfo(ApiModel):
    style_url: str
    attribution: Attribution
    world: ArchiveInfo
    extract: ArchiveInfo | None  # the active bucket archive drawn over the world map, if any


class AdminArchive(ArchiveInfo):
    sha256: str
    source: str
    added_at: str | None  # None for the bundled archive
    active: bool


class AdminMaps(ApiModel):
    bucket_available: bool
    active: str | None  # name of the active extract; None: only the world map
    world: AdminArchive
    archives: list[AdminArchive]


class SetActive(RequestModel):
    name: Annotated[str | None, Field(max_length=63)]


def _info(r: ArchiveRecord | Bundled) -> dict[str, Any]:
    bundled = isinstance(r, Bundled)
    return {
        "name": r.name,
        "label": "World (bundled)" if isinstance(r, Bundled) else r.label,
        "url": f"/api/maps/{r.name}.pmtiles",
        "bundled": bundled,
        "min_zoom": r.min_zoom,
        "max_zoom": r.max_zoom,
        "bounds": list(r.bounds),
        "size_bytes": r.size,
        "attribution": r.attribution,
    }


def _world(runtime: MapsRuntime) -> Bundled:
    world = runtime.bundled
    if world is None:
        raise api_error(
            503, "maps_unavailable", "The bundled world map is missing from this installation."
        )
    return world


def _active_record(manifest: Manifest) -> ArchiveRecord | None:
    return manifest.archives.get(manifest.active) if manifest.active else None


@router.get("", response_model=MapsInfo)
async def maps_info(
    _p: CurrentPrincipal, runtime: Maps, store: Store, response: Response
) -> MapsInfo:
    """What the map needs to start: the style URL, the archives it draws and the credit to show."""
    world = _world(runtime)
    record = _active_record(await runtime.manifest(store))
    response.headers["Cache-Control"] = CACHE_REVALIDATE
    return MapsInfo(
        style_url="/api/maps/style.json",
        attribution=Attribution(
            text=world.attribution, url=world.attribution_url, license=world.license
        ),
        world=ArchiveInfo(**_info(world)),
        extract=ArchiveInfo(**_info(record)) if record else None,
    )


@router.get("/style.json", responses={200: {"content": {"application/json": {}}}})
async def map_style(
    request: Request,
    _p: CurrentPrincipal,
    runtime: Maps,
    store: Store,
    lang: Annotated[str, Query(max_length=12, description="Label language, e.g. de")] = "en",
    theme: Annotated[Literal["light", "dark"], Query(description="Colours")] = "light",
) -> Response:
    """The MapLibre style. Every URL in it is this server's own."""
    if not style.valid_lang(lang):
        raise api_error(422, "invalid_language", "lang must be a language code such as en or de.")
    world = _world(runtime)
    record = _active_record(await runtime.manifest(store))
    doc = style.build_style(
        _origin(request),
        world,
        (record.name, record.attribution) if record else None,
        lang=lang,
        theme=theme,
    )
    body = style.style_bytes(doc)
    etag = f'"{hashlib.sha256(body).hexdigest()[:32]}"'
    headers = _base_headers({"ETag": etag, "Cache-Control": CACHE_REVALIDATE})
    if (inm := request.headers.get("if-none-match")) and etag_matches(inm, etag, weak=True):
        return Response(status_code=304, headers=headers)
    return Response(body, media_type="application/json", headers=headers)


@router.get("/fonts/{fontstack}/{glyph_range}.pbf")
async def glyphs(fontstack: str, glyph_range: str, _p: CurrentPrincipal, runtime: Maps) -> Response:
    known, path = style.glyph_file(runtime.maps_dir, fontstack, glyph_range)
    if not known:
        raise api_error(404, "glyphs_not_found", "No such font or glyph range.")
    # A range this server does not ship (other scripts) is an empty glyph set, not an error.
    body = await anyio.Path(path).read_bytes() if path is not None else b""
    return Response(
        body,
        media_type="application/x-protobuf",
        headers=_base_headers({"Cache-Control": CACHE_IMMUTABLE, "ETag": f'"{_digest(body)}"'}),
    )


def _digest(body: bytes) -> str:
    return hashlib.sha256(body).hexdigest()[:32]


# --- Range proxy ------------------------------------------------------------------------------


async def _disk_chunks(path: anyio.Path, span: Span | None, size: int) -> AsyncIterator[bytes]:
    start, end = (0, size - 1) if span is None else (span.start, span.end)
    async with await anyio.open_file(path, "rb") as f:
        await f.seek(start)
        remaining = end - start + 1
        while remaining > 0:
            chunk = await f.read(min(READ_CHUNK, remaining))
            if not chunk:
                raise OSError("the archive file is shorter than expected")
            remaining -= len(chunk)
            yield chunk


async def _aclose(it: object) -> None:
    close = getattr(it, "aclose", None)
    if close is not None:
        await close()


async def _stream(first: bytes, rest: AsyncIterator[bytes]) -> AsyncIterator[bytes]:
    try:
        yield first
        async for chunk in rest:
            yield chunk
    finally:
        await _aclose(rest)


@router.api_route("/{name}.pmtiles", methods=["GET", "HEAD"], responses=error_responses(404, 416))
async def archive_range(
    name: str, request: Request, _p: CurrentPrincipal, runtime: Maps, store: Store
) -> Response:
    """Serve ``Range: bytes=...`` of one archive: 206 with ``Content-Range``, 416 outside the file,
    200 with the whole file when there is no (usable) ``Range``."""
    world = runtime.bundled
    size: int
    if world is not None and name == world.name:
        size = world.size
        opener = None
    else:
        record = (await runtime.manifest(store)).archives.get(name)
        if record is None or store is None:
            raise api_error(404, "map_not_found", "No such map archive.")
        size = record.size
        opener = (store, registry.archive_key(name))

    etag = f'"{name}"'  # immutable: a name is never reused for other bytes
    headers = _base_headers(
        {
            "ETag": etag,
            "Accept-Ranges": "bytes",
            "Cache-Control": CACHE_IMMUTABLE,
            "Content-Type": "application/octet-stream",
        }
    )
    if_none_match = request.headers.get("if-none-match")
    if if_none_match is not None and etag_matches(if_none_match, etag, weak=True):
        return Response(status_code=304, headers=headers)

    range_header = request.headers.get("range")
    if_range = request.headers.get("if-range")
    if range_header is not None and if_range is not None and if_range.strip() != etag:
        range_header = None  # another version: send everything
    span = parse_range(range_header, size)
    if isinstance(span, Unsatisfiable):
        return JSONResponse(
            {
                "detail": {
                    "code": "range_not_satisfiable",
                    "message": "That range is outside the file.",
                }
            },
            status_code=416,
            headers={**headers, "Content-Range": f"bytes */{size}"},
        )
    if span is None:
        status, length = 200, size
    else:
        status, length = 206, span.length
        headers["Content-Range"] = f"bytes {span.start}-{span.end}/{size}"
    headers["Content-Length"] = str(length)
    if request.method == "HEAD" or length == 0:
        return Response(status_code=status, headers=headers)

    upstream: AsyncIterator[bytes]
    try:
        if opener is None:
            assert world is not None  # noqa: S101 - narrowed above
            upstream = _disk_chunks(anyio.Path(world.path), span, size)
        else:
            bucket, key = opener
            rng = ByteRange(span.start, span.end) if span else None
            upstream = await bucket.get(key, byte_range=rng)
        try:
            first = await anext(upstream)
        except StopAsyncIteration:
            raise OSError("empty read") from None
    except NotFound:
        log.error("map archive %s is missing from the bucket", name)
        raise api_error(502, "map_missing", "The map file is not in the bucket.") from None
    except StorageUnavailable:
        raise api_error(
            503, "storage_unavailable", "The bucket is not reachable.", headers={"Retry-After": "5"}
        ) from None
    except (StorageError, OSError) as exc:
        log.error("reading map archive %s failed: %s", name, type(exc).__name__)
        raise api_error(502, "map_read_failed", "The map file could not be read.") from None
    body = _stream(first, upstream)
    # DecryptedStream is a generic "stream and always close the upstream read" response.
    return DecryptedStream(body, upstream, status_code=status, headers=headers)


# --- Admin ------------------------------------------------------------------------------------


def _admin_world(world: Bundled, active: bool) -> AdminArchive:
    return AdminArchive(
        **_info(world),
        sha256=world.sha256,
        source=str(world.source.get("build", "bundled")),
        added_at=None,
        active=active,
    )


def _admin_record(r: ArchiveRecord, active: bool) -> AdminArchive:
    return AdminArchive(
        **_info(r), sha256=r.sha256, source=r.source, added_at=r.added_at.isoformat(), active=active
    )


async def _admin_view(runtime: MapsRuntime, store: ObjectStore | None) -> AdminMaps:
    world = _world(runtime)
    manifest = await runtime.manifest(store)
    return AdminMaps(
        bucket_available=store is not None,
        active=manifest.active,
        world=_admin_world(world, active=manifest.active is None),
        archives=[
            _admin_record(r, active=r.name == manifest.active)
            for r in sorted(manifest.archives.values(), key=lambda r: (r.added_at, r.name))
        ],
    )


@admin_router.get("", response_model=AdminMaps)
async def admin_maps(_owner: Owner, runtime: Maps, store: Store) -> AdminMaps:
    """The bundled archive, the archives in the bucket and which one is active."""
    runtime.invalidate()
    return await _admin_view(runtime, store)


@admin_router.put("/active", response_model=AdminMaps, responses=error_responses(404, 409))
async def set_active(
    body: SetActive, owner: Owner, runtime: Maps, store: Store, db: Db
) -> AdminMaps:
    """Choose the bucket archive drawn over the world map, or ``null`` for the world map only."""
    if store is None:
        raise api_error(409, "no_bucket", "No bucket is connected, so there are no extra maps.")
    actor = owner.user.id
    try:
        await registry.set_active(store, body.name)
    except MapsError as exc:
        status = 404 if exc.code == "unknown_archive" else 409
        raise api_error(status, exc.code, str(exc)) from None
    except StorageError:
        raise api_error(503, "storage_unavailable", "The bucket is not reachable.") from None
    runtime.invalidate()
    audit(db, "maps.activate", actor_id=actor, target=body.name or "world")
    await db.commit()
    return await _admin_view(runtime, store)


__all__ = ["MapsRuntime", "admin_router", "router"]
