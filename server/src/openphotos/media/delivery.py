"""Serving decrypted media over HTTP (OP-029): Range, validators, caching and safe headers.

This module knows nothing about the database or about who may read an object. The caller
(``openphotos.api.assets``) has already decided that the signed-in user may read it and passes a
``Target`` (what ``stored_objects`` and ``assets`` say) plus the library key. What is here:

* RFC 9110 conditional and range handling. ``If-Match`` (412), ``If-None-Match`` (304 for ``GET``
  and ``HEAD``), a single ``Range`` (206, or 416 with ``Content-Range: bytes */size``) and
  ``If-Range``. A request for several ranges is answered with ``200`` and the whole body: RFC 9110
  14.2 lets a server ignore ``Range``, no target browser asks for ``multipart/byteranges`` for
  media, and the encryption design (3.5) makes the same choice. A ``Range`` that is malformed or
  names another unit is ignored the same way.
* A strong ``ETag`` built from the stored object's id and the library key version, so it carries
  no information about the plaintext (a hash of the content would show that two users hold the
  same file). Objects are write-once, so the id identifies the bytes.
* Streaming with bounded memory: chunks are decrypted and verified one at a time as the bucket
  delivers them (encryption design 7.2), the first chunk is read before the status line is sent so
  a missing or damaged object becomes a clean error response, and the upstream read is closed when
  the client goes away.
* A copy without its location (OP-063): with ``Target.patches`` those bytes are overwritten in
  the decrypted stream. The length does not change, so ranges work as before; the ``ETag`` does.
* Headers that make an uploaded file harmless: ``X-Content-Type-Options: nosniff``, a CSP with
  ``default-src 'none'; sandbox``, no inline rendering of SVG or of anything that is not an image,
  video or audio type, and an RFC 6266 ``Content-Disposition`` with a sanitised file name.
"""

import logging
import re
import unicodedata
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Final
from urllib.parse import quote

import anyio
from fastapi import HTTPException, Request, Response
from fastapi.responses import JSONResponse, StreamingResponse
from starlette.types import Send

from openphotos.api.errors import api_error
from openphotos.crypto.errors import CryptoError
from openphotos.crypto.keks import Kek, KekKind
from openphotos.crypto.ophe import Expect, Role
from openphotos.crypto.store import EncryptedStore, window_key
from openphotos.media import scrub
from openphotos.media.pyramid import Pyramid, span
from openphotos.storage.ciphertext_cache import CiphertextCache
from openphotos.storage.errors import (
    InvalidRange,
    NotFound,
    SizeMismatch,
    StorageError,
    StorageUnavailable,
)
from openphotos.storage.types import ByteRange

log = logging.getLogger("openphotos.media")

# --- Variants ---------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Variant:
    """One kind of file an asset can have, as named in the URL."""

    name: str  # the URL segment
    role: str  # stored_objects.role
    mime: str | None  # None: the asset's own type (the original)
    cache: str  # "original", "derivative" or "video"
    suffix: str  # file name suffix for downloads of derivatives


# Role names are the ones in ``db.models.OBJECT_ROLES`` and ``crypto.ophe.Role``. ``facecrop`` is
# not in this list: it belongs to a face, not to an asset (``FACE_PICTURE``).
VARIANTS: Final[dict[str, Variant]] = {
    v.name: v
    for v in (
        Variant("original", "original", None, "original", ""),
        Variant("thumb", "thumb256", "image/webp", "derivative", "-thumb.webp"),
        Variant("thumb_s", "thumb_s", "image/webp", "derivative", "-thumb-s.webp"),
        Variant("thumb_m", "thumb_m", "image/webp", "derivative", "-thumb-m.webp"),
        Variant("preview", "preview2048", "image/webp", "derivative", "-preview.webp"),
        Variant("poster", "poster", "image/webp", "derivative", "-poster.webp"),
        Variant("video", "video720", "video/mp4", "video", "-720p.mp4"),
    )
}

# The ``video`` variant of a video with no proxy (browser-playable original, proxy switched off or
# skipped by a limit; ``asset_videos.proxy_status``): the original itself, cached like a proxy.
VIDEO_ORIGINAL: Final = Variant("video", "original", None, "video", "")

# The picture of a face (``GET /api/faces/{id}/picture``).
FACE_PICTURE: Final = Variant("face", "facecrop", "image/webp", "derivative", "-face.webp")

ONE_YEAR = 31_536_000
ONE_DAY = 86_400
CACHE_ORIGINAL = "private, no-cache, no-transform"
CACHE_REVALIDATE = "private, no-cache"
CACHE_IMMUTABLE = f"private, max-age={ONE_YEAR}, immutable"
CACHE_VIDEO = f"private, max-age={ONE_DAY}"

CSP = "default-src 'none'; sandbox"
SECURITY_HEADERS: Final[dict[str, str]] = {
    "X-Content-Type-Options": "nosniff",
    "Content-Security-Policy": CSP,
    "Cross-Origin-Resource-Policy": "same-origin",
    "Referrer-Policy": "no-referrer",
}


@dataclass(frozen=True, slots=True)
class Target:
    """A stored object the caller has already authorised, with what the headers need."""

    asset_id: uuid.UUID
    library_id: uuid.UUID
    object_id: uuid.UUID  # stored_objects.id
    key: str  # bucket key (never sent to the client)
    role: str  # stored_objects.role
    header: bytes  # stored_objects.crypto_header
    plaintext_bytes: int
    key_version: int  # stored_objects.library_key_version
    variant: Variant
    mime: str  # the asset's own MIME type; derivatives use ``variant.mime``
    file_name: str  # the asset's file name
    # What to overwrite so the reader does not get the location (``scrub.encode``); None: as is.
    patches: bytes | None = None

    @property
    def content_type(self) -> str:
        return self.variant.mime or self.mime

    @property
    def etag(self) -> str:
        tag = etag_of(self.object_id, self.key_version)
        return tag if self.patches is None else f'{tag[:-1]}-l{scrub.SCRUB_VERSION}"'

    @property
    def version(self) -> str:
        """The token a client puts in ``?v=`` to make a derivative URL immutable."""
        return self.etag.strip('"')

    @property
    def expect(self) -> Expect:
        return Expect(
            Role.from_label(self.role), self.library_id, self.object_id, self.key_version,
            KekKind.LIBRARY,
        )  # fmt: skip


def etag_of(object_id: uuid.UUID, key_version: int) -> str:
    """Strong validator: the object's identity and the key version, nothing about its content."""
    return f'"{object_id.hex}-{key_version}"'


# --- Header helpers ---------------------------------------------------------------------------


def inline_safe(mime: str) -> bool:
    """May a browser render this type in place? Images (not SVG), video and audio only: anything
    else, SVG and HTML included, is a download."""
    base = mime.split(";", 1)[0].strip().lower()
    if base == "image/svg" or "svg" in base or base.endswith(("+xml", "/xml", "/html")):
        return False
    return base.startswith(("image/", "video/", "audio/"))


_UNSAFE_NAME_CHARS = re.compile(r"[\x00-\x1f\x7f/\\\"<>|:*?]")


def clean_download_name(name: str, fallback: str = "download") -> str:
    """A file name that is safe to put in a header and in a download dialog."""
    out = []
    for ch in name:
        cat = unicodedata.category(ch)
        if cat in ("Cc", "Cf", "Cs", "Co", "Cn", "Zl", "Zp"):  # controls, bidi marks, surrogates
            continue
        out.append("_" if _UNSAFE_NAME_CHARS.match(ch) else ch)
    cleaned = "".join(out).strip().strip(".")
    if len(cleaned) > 150:
        stem, dot, ext = cleaned.rpartition(".")
        cleaned = (
            (stem[: 150 - len(ext) - 1] + "." + ext) if dot and len(ext) <= 10 else cleaned[:150]
        )
    return cleaned or fallback


def content_disposition(disposition: str, file_name: str | None) -> str:
    """RFC 6266 ``Content-Disposition`` with an ASCII fallback and an RFC 8187 ``filename*``."""
    if file_name is None:
        return disposition
    clean = clean_download_name(file_name)
    ascii_name = (
        clean.encode("ascii", "replace").decode("ascii").replace("?", "_").replace("%", "_")
    )
    encoded = quote(clean.encode("utf-8"), safe="!#$&+-.^_`|~")
    return f"{disposition}; filename=\"{ascii_name}\"; filename*=UTF-8''{encoded}"


_ETAG_ITEM = re.compile(r'\s*(\*|(?:W/)?"[^"]*")\s*(?:,|$)')


def _etag_list(value: str) -> list[str] | None:
    """Parse an ``If-Match`` / ``If-None-Match`` value; ``None`` if it is not a valid list."""
    items: list[str] = []
    pos = 0
    value = value.strip()
    if not value:
        return None
    while pos < len(value):
        m = _ETAG_ITEM.match(value, pos)
        if m is None:
            return None
        items.append(m.group(1))
        pos = m.end()
    return items


def _opaque(tag: str) -> str:
    return tag[2:] if tag.startswith("W/") else tag


# --- Range ------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Span:
    start: int
    end: int  # inclusive

    @property
    def length(self) -> int:
        return self.end - self.start + 1


class Unsatisfiable:
    """The ``Range`` header is valid but selects nothing of this object (416)."""


UNSATISFIABLE: Final = Unsatisfiable()
_RANGE_SPEC = re.compile(r"^(?:([0-9]{1,18})-([0-9]{1,18})?|-([0-9]{1,18}))$")


def parse_range(value: str | None, size: int) -> Span | Unsatisfiable | None:
    """RFC 9110 14.1.2 for one object of ``size`` bytes.

    Returns the span to send, ``UNSATISFIABLE`` (416), or ``None`` when the header must be
    ignored and the whole object sent: absent, another unit, malformed, more than one range.
    """
    if value is None or len(value) > 512:
        return None
    unit, eq, spec_list = value.partition("=")
    if not eq or unit.strip().lower() != "bytes":
        return None
    specs = [s.strip() for s in spec_list.split(",") if s.strip()]
    if len(specs) != 1:
        return None  # none, or several (we send the whole body; see the module docstring)
    m = _RANGE_SPEC.match(specs[0])
    if m is None:
        return None
    first, last, suffix = m.groups()
    if suffix is not None:
        n = int(suffix)
        if n == 0 or size == 0:
            return UNSATISFIABLE
        return Span(max(size - n, 0), size - 1)
    start = int(first)
    if last is not None and int(last) < start:
        return None  # invalid: last-pos < first-pos
    if start >= size:
        return UNSATISFIABLE
    end = size - 1 if last is None else min(int(last), size - 1)
    return Span(start, end)


# --- Response ---------------------------------------------------------------------------------


class DecryptedStream(StreamingResponse):
    """A streaming response that always closes the upstream read: after the last byte, on a
    client that went away (``OSError`` from ``send``, or cancellation) and on an error."""

    def __init__(
        self,
        body: AsyncIterator[bytes],
        upstream: AsyncIterator[bytes],
        *,
        status_code: int,
        headers: dict[str, str],
    ) -> None:
        super().__init__(body, status_code=status_code, headers=headers)
        self._body = body
        self._upstream = upstream

    async def stream_response(self, send: Send) -> None:
        try:
            await super().stream_response(send)
        finally:
            with anyio.CancelScope(shield=True):
                await _aclose(self._body)
                await _aclose(self._upstream)


async def _aclose(it: object) -> None:
    close = getattr(it, "aclose", None)
    if close is not None:
        try:
            await close()
        except Exception:  # noqa: BLE001 - closing must never mask the real outcome
            log.debug("error while closing a media stream", exc_info=True)


def storage_failure(exc: Exception, target: Target) -> HTTPException:
    if isinstance(exc, NotFound):
        log.error("stored object %s is missing from the bucket", target.object_id)
        return api_error(502, "object_missing", "The file is not in the bucket.")
    if isinstance(exc, StorageUnavailable):
        return api_error(
            503, "storage_unavailable", "The bucket is not reachable.", headers={"Retry-After": "5"}
        )
    if isinstance(exc, CryptoError | InvalidRange | SizeMismatch):
        log.error("stored object %s failed verification: %s", target.object_id, type(exc).__name__)
        return api_error(500, "integrity_error", "The stored file failed verification.")
    log.error("reading stored object %s failed: %s", target.object_id, type(exc).__name__)
    return api_error(502, "storage_error", "The bucket returned an error.")


async def _stream_body(
    first: bytes,
    rest: AsyncIterator[bytes],
    target: Target,
    cache: CiphertextCache | None = None,
) -> AsyncIterator[bytes]:
    try:
        yield first
        async for chunk in rest:
            yield chunk
    except (CryptoError, StorageError) as exc:
        # Headers are out already: the connection is reset, never ended cleanly (design 7.2).
        log.error(
            "stored object %s failed during streaming: %s", target.object_id, type(exc).__name__
        )
        if cache is not None:
            cache.evict([target.key])  # a damaged cached copy must not fail the next request too
        raise
    finally:
        await _aclose(rest)


async def _open(
    estore: EncryptedStore,
    target: Target,
    kek: Kek,
    span: Span | None,
    cache: CiphertextCache | None = None,
) -> tuple[bytes, AsyncIterator[bytes]]:
    """Start the read and decrypt its first chunk, so errors found now become real responses.

    ``cache`` is used for small derivatives only; the cache itself refuses anything else. A
    cached copy that fails verification is dropped and the object is read from the bucket once
    more, so a damaged file on the cache disk never becomes a lasting error."""
    cache = cache if target.variant.cache == "derivative" else None
    for attempt in (1, 2):
        held = cache is not None and target.key in cache
        try:
            return await _start(estore, target, kek, span, cache)
        except (CryptoError, StorageError) as exc:
            if cache is not None and isinstance(exc, CryptoError | SizeMismatch):
                cache.evict([target.key])  # never keep what failed verification
                if held and attempt == 1:
                    continue
            raise storage_failure(exc, target) from None
    raise AssertionError("unreachable")  # pragma: no cover


async def _start(
    estore: EncryptedStore,
    target: Target,
    kek: Kek,
    span: Span | None,
    cache: CiphertextCache | None,
) -> tuple[bytes, AsyncIterator[bytes]]:
    upstream: AsyncIterator[bytes] | None = None
    try:
        if span is None:
            upstream = await estore.get(
                target.key,
                kek=kek,
                expect=target.expect,
                header=target.header,
                plaintext_bytes=target.plaintext_bytes,
                cache=cache,
            )
        else:
            upstream = await estore.get_range(
                target.key,
                ByteRange(span.start, span.end),
                kek=kek,
                expect=target.expect,
                header=target.header,
                plaintext_bytes=target.plaintext_bytes,
                cache=cache,
            )
        try:
            first = await anext(upstream)
        except StopAsyncIteration:
            raise CryptoError("the object ended before its first chunk") from None
    except (CryptoError, StorageError):
        if upstream is not None:
            await _aclose(upstream)
        raise
    return first, upstream


def cache_control(target: Target, requested_version: str | None) -> str:
    """Originals revalidate. A derivative is immutable only at a URL that names its current
    version (``?v=``): then a regenerated file has a new URL. Without it, it revalidates."""
    kind = target.variant.cache
    if kind == "original":
        return CACHE_ORIGINAL
    if requested_version != target.version:
        return CACHE_REVALIDATE
    return CACHE_IMMUTABLE if kind == "derivative" else CACHE_VIDEO


def etag_matches(header: str, etag: str, *, weak: bool) -> bool | None:
    items = _etag_list(header)
    if items is None:
        return None
    for item in items:
        if item == "*":
            return True
        if weak:
            if _opaque(item) == etag:
                return True
        elif item == etag:  # strong comparison: a weak tag never matches
            return True
    return False


async def deliver(
    request: Request,
    target: Target,
    estore: EncryptedStore,
    kek: Kek,
    *,
    download: bool = False,
    requested_version: str | None = None,
    cache: CiphertextCache | None = None,
) -> Response:
    """Answer ``GET`` or ``HEAD`` for ``target`` (already authorised)."""
    size = target.plaintext_bytes
    etag = target.etag

    safe = inline_safe(target.content_type)
    content_type = target.content_type if safe else "application/octet-stream"
    as_attachment = download or not safe
    file_name = target.file_name
    if target.variant.suffix:
        stem = file_name.rsplit(".", 1)[0] if "." in file_name else file_name
        file_name = stem + target.variant.suffix
    disposition = content_disposition(
        "attachment" if as_attachment else "inline",
        file_name if (as_attachment or target.variant.name == "original") else None,
    )
    base = {
        "ETag": etag,
        "Accept-Ranges": "bytes",
        "Cache-Control": cache_control(target, requested_version),
        **SECURITY_HEADERS,
    }

    # RFC 9110 13.2.2: If-Match, then If-None-Match, then Range with If-Range.
    if_match = request.headers.get("if-match")
    if if_match is not None and etag_matches(if_match, etag, weak=False) is False:
        return _plain(412, base)
    if_none_match = request.headers.get("if-none-match")
    if if_none_match is not None and etag_matches(if_none_match, etag, weak=True):
        response = _plain(304, base)
        del response.headers["content-length"]
        return response

    range_header = request.headers.get("range")
    if_range = request.headers.get("if-range")
    if range_header is not None and if_range is not None and if_range.strip() != etag:
        range_header = None  # a different version, a weak tag or a date: send it all
    span = parse_range(range_header, size)
    if isinstance(span, Unsatisfiable):
        response = JSONResponse(
            {
                "detail": {
                    "code": "range_not_satisfiable",
                    "message": "That range is outside the file.",
                }
            },
            status_code=416,
            headers={**base, "Content-Range": f"bytes */{size}"},
        )
        return response

    headers = {**base, "Content-Type": content_type, "Content-Disposition": disposition}
    if span is None:
        status, length, window = 200, size, None
    else:
        status, length, window = 206, span.length, span
        headers["Content-Range"] = f"bytes {span.start}-{span.end}/{size}"
    headers["Content-Length"] = str(length)

    if request.method == "HEAD" or length == 0:
        return Response(status_code=status, headers=headers)

    cache = cache if target.variant.cache == "derivative" else None
    first, upstream = await _open(estore, target, kek, window, cache)
    rest = upstream
    if target.patches is not None:
        patches = scrub.decode(target.patches)
        at = window.start if window is not None else 0
        rest = scrub.apply(upstream, patches, at + len(first))
        first = scrub.patch_bytes(first, at, patches)
    body = _stream_body(first, rest, target, cache)
    return DecryptedStream(body, upstream, status_code=status, headers=headers)


def _plain(status: int, headers: dict[str, str]) -> Response:
    return Response(status_code=status, headers=headers)


# --- Deep-zoom tiles (OP-039) -----------------------------------------------------------------
#
# A photo's tiles are one encrypted object, the pack (``jobs/tiles.py``). A tile is a byte range
# of its plaintext, found with the index in ``asset_tiles`` (``media/pyramid.py``), read with one
# ranged GET of the covering 64 KiB chunks, decrypted, verified and sent whole (a tile is small).
# The ciphertext cache keeps that window of chunks (``cache_window``), so a tile seen before
# costs no bucket request; without the cache everything still works, one GET per tile.

TILES_VARIANT: Final = Variant("tiles", "tiles", None, "derivative", "")
TILE_MIMES: Final = {"webp": "image/webp", "jpeg": "image/jpeg"}


@dataclass(frozen=True, slots=True)
class TilePack:
    """An authorised asset's pack: ``stored_objects`` (the object) and ``asset_tiles`` (the
    geometry and index)."""

    asset_id: uuid.UUID
    library_id: uuid.UUID
    object_id: uuid.UUID
    key: str
    header: bytes
    plaintext_bytes: int
    key_version: int
    width: int
    height: int
    tile_size: int
    overlap: int
    format: str
    source: str
    offsets: bytes

    @property
    def pyramid(self) -> Pyramid:
        return Pyramid(self.width, self.height, self.tile_size, self.overlap)

    @property
    def etag(self) -> str:
        return etag_of(self.object_id, self.key_version)

    @property
    def version(self) -> str:
        """The ``tiles`` entry of the asset's ``variants``; the ``?v=`` of manifest and tiles."""
        return self.etag.strip('"')

    @property
    def mime(self) -> str:
        return TILE_MIMES.get(self.format, "application/octet-stream")

    def target(self) -> Target:
        return Target(
            asset_id=self.asset_id,
            library_id=self.library_id,
            object_id=self.object_id,
            key=self.key,
            role="tiles",
            header=self.header,
            plaintext_bytes=self.plaintext_bytes,
            key_version=self.key_version,
            variant=TILES_VARIANT,
            mime=self.mime,
            file_name="",
        )


def manifest_of(pack: TilePack) -> dict[str, object]:
    """The manifest body (camelCase), as documented in server/README.md "Deep zoom"."""
    pyramid = pack.pyramid
    base = f"/api/assets/{pack.asset_id}/tiles"
    return {
        "width": pack.width,
        "height": pack.height,
        "tileSize": pack.tile_size,
        "overlap": pack.overlap,
        "format": pack.format,
        "mime": pack.mime,
        "minLevel": pyramid.min_level,
        "maxLevel": pyramid.max_level,
        "levels": [
            {
                "level": lv.level,
                "width": lv.width,
                "height": lv.height,
                "columns": lv.columns,
                "rows": lv.rows,
            }
            for lv in pyramid.levels
        ],
        "tileCount": pyramid.count,
        "version": pack.version,
        "source": pack.source,
        "tileUrl": f"{base}/{{level}}/{{x}}_{{y}}?v={pack.version}",
    }


def _versioned_cache(requested_version: str | None, version: str) -> str:
    return CACHE_IMMUTABLE if requested_version == version else CACHE_REVALIDATE


def deliver_manifest(
    request: Request, pack: TilePack, *, requested_version: str | None = None
) -> Response:
    headers = {
        "ETag": pack.etag,
        "Cache-Control": _versioned_cache(requested_version, pack.version),
        "X-Content-Type-Options": "nosniff",
    }
    if_none_match = request.headers.get("if-none-match")
    if if_none_match is not None and etag_matches(if_none_match, pack.etag, weak=True):
        response = _plain(304, headers)
        del response.headers["content-length"]
        return response
    return JSONResponse(manifest_of(pack), headers=headers)


def tile_etag(pack: TilePack, level: int, x: int, y: int) -> str:
    return f'"{pack.object_id.hex}-{pack.key_version}-{level}-{x}-{y}"'


async def deliver_tile(
    request: Request,
    pack: TilePack,
    level: int,
    x: int,
    y: int,
    estore: EncryptedStore,
    kek: Kek,
    *,
    requested_version: str | None = None,
    cache: CiphertextCache | None = None,
) -> Response:
    """Answer ``GET`` or ``HEAD`` for one tile of an authorised pack. 404 for a tile that is not
    in the pyramid."""
    index = pack.pyramid.index(level, x, y)
    if index is None:
        raise api_error(404, "not_found", "No such file.")
    target = pack.target()
    try:
        start, end = span(pack.offsets, index)
        if end > pack.plaintext_bytes:
            raise ValueError("tile past the end of the pack")
    except (ValueError, IndexError):
        log.error("tile index of object %s is damaged", pack.object_id)
        raise api_error(500, "integrity_error", "The stored file failed verification.") from None
    etag = tile_etag(pack, level, x, y)
    headers = {
        "ETag": etag,
        "Cache-Control": _versioned_cache(requested_version, pack.version),
        **SECURITY_HEADERS,
    }
    if_none_match = request.headers.get("if-none-match")
    if if_none_match is not None and etag_matches(if_none_match, etag, weak=True):
        response = _plain(304, headers)
        del response.headers["content-length"]
        return response
    headers["Content-Type"] = pack.mime
    headers["Content-Length"] = str(end - start)
    if request.method == "HEAD":
        return Response(status_code=200, headers=headers)
    body = await _read_tile(estore, target, kek, start, end, cache)
    return Response(content=body, status_code=200, headers=headers)


async def _read_tile(
    estore: EncryptedStore,
    target: Target,
    kek: Kek,
    start: int,
    end: int,
    cache: CiphertextCache | None,
) -> bytes:
    """The decrypted bytes ``[start, end)`` of the pack. A cached window that fails
    verification is dropped and read again from the bucket, once."""
    for attempt in (1, 2):
        try:
            stream = await estore.get_range(
                target.key,
                ByteRange(start, end - 1),
                kek=kek,
                expect=target.expect,
                header=target.header,
                plaintext_bytes=target.plaintext_bytes,
                cache=cache,
                cache_window=True,
            )
            try:
                body = b"".join([chunk async for chunk in stream])
            finally:
                await _aclose(stream)
            if len(body) != end - start:
                raise SizeMismatch(f"tile is {len(body)} bytes, expected {end - start}")
            return body
        except (CryptoError, StorageError) as exc:
            if cache is not None and isinstance(exc, CryptoError | SizeMismatch):
                log2 = target.header[6]
                cache.evict(
                    [
                        target.key,
                        window_key(target.key, start, end - 1, target.plaintext_bytes, log2),
                    ]
                )
                if attempt == 1:
                    continue
            raise storage_failure(exc, target) from None
    raise AssertionError("unreachable")  # pragma: no cover
