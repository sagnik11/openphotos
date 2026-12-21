"""The timeline index (OP-034): the whole filtered, ordered result as one compact binary payload.

The web client lays the timeline out from this index (justified rows, groups, the scrubber) before
it has a single row, then fetches full rows and thumbnails only for what is near the viewport
(``POST /api/assets/rows``). The format is documented in server/README.md, "Timeline index"; in
short, after a 32-byte header the payload is columnar, one entry per visible item in timeline
order, each column aligned so a browser can view it as a typed array without copying:

========  =========================  =====================================================
Column    Type (little-endian)       Meaning
========  =========================  =====================================================
ids       16 bytes                   the asset id (the UUID's 16 bytes, as ``uuid_send``)
keys      float64                    ``taken_at_sort`` as microseconds since 1970-01-01T00:00
                                     of the wall clock (no time zone), exact below 2^53
aspect    uint16                     oriented width / height, ``round(log2(r) * 4096) +
                                     32768`` clamped to 1..65535; 0 when unknown
color     uint16                     dominant colour, RGB565; 0 when unknown
flags     uint8                      see ``FLAG_*``
(pad)                                zero bytes up to a multiple of 4
video     uint32 x m, uint32 x m     positions (ascending) and durations in ms of the m videos
========  =========================  =====================================================

That is 29 bytes per item plus 8 per video: 2.9 MB for 100 000 photos before compression.
"""

import gzip
import hashlib
import json
import math
import struct
import sys
import uuid
from array import array
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Literal, NamedTuple, cast

from sqlalchemy import (
    BigInteger,
    ColumnElement,
    Float,
    Integer,
    LargeBinary,
    and_,
    case,
    exists,
    extract,
    false,
    func,
    select,
)
from sqlalchemy import cast as sql_cast
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from openphotos.db.models import Album, AlbumShare, Asset, Library, LibrarySequence
from openphotos.library.listing import Filter, conditions

MAGIC = b"OPTL"
VERSION = 1
MEDIA_TYPE = "application/vnd.openphotos.timeline-index"
# magic, version, header flags (0), item count, video count, sync token, 8 reserved bytes
HEADER = struct.Struct("<4sHHIId8x")  # 32 bytes

ITEM_BYTES = 16 + 8 + 2 + 2 + 1
VIDEO_BYTES = 4 + 4

FLAG_VIDEO = 1 << 0
FLAG_FAVORITE = 1 << 1  # the viewer's own favorite (never set on another library's asset)
FLAG_RAW = 1 << 2  # the file itself is a RAW
FLAG_PAIR = 1 << 3  # it has a live RAW+JPEG partner (the displayed JPEG carries the RAW)
PREVIEW_SHIFT = 4  # bits 4-5: 0 pending, 1 ready, 2 failed, 3 unsupported
FLAG_FOREIGN = 1 << 6  # the asset lives in another library (a shared album)

PREVIEW_CODES = {"ready": 1, "failed": 2, "unsupported": 3}

ASPECT_SCALE = 4096  # steps per doubling: 0.017 % per step
ASPECT_BIAS = 32768  # so 1:1 is 32768; the range is 1/256 to 256

Kind = Literal["photo", "video"]


@dataclass(frozen=True)
class IndexFilter:
    """The listing's filter (``openphotos.library.listing.Filter``) plus kind and a date range
    on the timeline key, ``taken_from`` inclusive and ``taken_to`` exclusive (wall clock)."""

    favorite: bool = False
    album_id: uuid.UUID | None = None
    q: str | None = None
    include_raw_pairs: bool = False
    kind: Kind | None = None
    taken_from: datetime | None = None
    taken_to: datetime | None = None

    def canonical(self) -> str:
        """A stable text form for the ETag."""
        return json.dumps(
            [
                self.favorite,
                str(self.album_id) if self.album_id else None,
                (self.q or "").lower() or None,
                self.include_raw_pairs,
                self.kind,
                self.taken_from.isoformat() if self.taken_from else None,
                self.taken_to.isoformat() if self.taken_to else None,
            ],
            separators=(",", ":"),
        )


# (id, key_us, aspect, color, flags, duration_ms): what the query returns, in that order.
IndexTuple = tuple[bytes, int, int, int, int, int]


class IndexRow(NamedTuple):
    """One item, already quantised (the query does it in SQL; ``make_row`` in Python)."""

    id: bytes  # 16 bytes
    key_us: int
    aspect: int  # quantize_aspect
    color: int  # rgb565
    flags: int  # FLAG_* and the preview code
    duration_ms: int  # videos; ignored otherwise


# --- Quantisation (the reference; ``index_select`` computes the same in SQL) -----------------


def quantize_aspect(width: int | None, height: int | None) -> int:
    if not width or not height or width <= 0 or height <= 0:
        return 0
    q = round(math.log2(width / height) * ASPECT_SCALE) + ASPECT_BIAS
    return min(65535, max(1, q))


def aspect_of(q: int) -> float | None:
    """The inverse of ``quantize_aspect`` (tests and documentation)."""
    return None if q == 0 else 2.0 ** ((q - ASPECT_BIAS) / ASPECT_SCALE)


def rgb565(color: bytes | None) -> int:
    if color is None or len(color) != 3:
        return 0
    r, g, b = color[0], color[1], color[2]
    value = ((r >> 3) << 11) | ((g >> 2) << 5) | (b >> 3)
    return value or 1  # 0 means "no colour"; black becomes the darkest blue, which looks the same


def flags_for(
    *,
    kind: str,
    is_raw: bool = False,
    favorite: bool = False,
    paired: bool = False,
    preview_status: str | None = None,
    foreign: bool = False,
) -> int:
    flags = PREVIEW_CODES.get(preview_status or "", 0) << PREVIEW_SHIFT
    if kind == "video":
        flags |= FLAG_VIDEO
    if favorite and not foreign:
        flags |= FLAG_FAVORITE
    if is_raw:
        flags |= FLAG_RAW
    if paired:
        flags |= FLAG_PAIR
    if foreign:
        flags |= FLAG_FOREIGN
    return flags


def make_row(
    asset_id: bytes,
    key_us: int,
    *,
    width: int | None,
    height: int | None,
    kind: str = "photo",
    color: bytes | None = None,
    duration_ms: int | None = None,
    **flags: bool | str | None,
) -> IndexRow:
    """An ``IndexRow`` from asset fields, the way ``index_select`` computes it."""
    return IndexRow(
        asset_id,
        key_us,
        quantize_aspect(width, height),
        rgb565(color),
        flags_for(kind=kind, **flags),  # type: ignore[arg-type]
        duration_ms or 0,
    )


# --- Encoding ---------------------------------------------------------------------------------


def _le(values: array) -> bytes:
    if sys.byteorder == "big":  # pragma: no cover - every supported server is little-endian
        values.byteswap()
    return values.tobytes()


def encode_index(rows: Sequence[IndexTuple], sync_token: int) -> bytes:
    """The payload for ``rows``, already in timeline order. Column-wise, so the per-item work
    is C loops (about 0.1 s for 100 000 items)."""
    n = len(rows)
    ids, keys, aspects, colors, flags, durations = zip(*rows, strict=True) if n else ((),) * 6
    id_blob = b"".join(ids)
    if len(id_blob) != 16 * n:
        raise ValueError("an id must be 16 bytes")
    videos = [i for i, f in enumerate(flags) if f & FLAG_VIDEO]
    video_ms = array("I", [min(max(durations[i], 0), 0xFFFFFFFF) for i in videos])
    out = bytearray(HEADER.pack(MAGIC, VERSION, 0, n, len(videos), float(sync_token)))
    out += id_blob
    out += _le(array("d", keys))
    out += _le(array("H", aspects))
    out += _le(array("H", colors))
    out += bytes(flags)
    out += bytes(-len(out) % 4)
    out += _le(array("I", videos))
    out += _le(video_ms)
    return bytes(out)


def encoded_size(count: int, videos: int) -> int:
    """The exact payload size for ``count`` items of which ``videos`` are videos."""
    body = HEADER.size + ITEM_BYTES * count
    return body + (-body % 4) + VIDEO_BYTES * videos


def gzip_payload(data: bytes) -> bytes:
    """Level 1: the ids are random and do not compress at any level, so higher levels cost
    two to three times the CPU (0.15 s against 0.37 s for 100 000 items) for 4 % fewer bytes."""
    return gzip.compress(data, compresslevel=1, mtime=0)


# --- Query ------------------------------------------------------------------------------------

_Partner = aliased(Asset, name="tl_partner")


def index_conditions(viewer_library: uuid.UUID, flt: IndexFilter) -> list[ColumnElement[bool]]:
    """The listing's conditions (trash, album scope, favorites, RAW twins, file-name search) plus
    kind, the date range and the purge mark. The caller has checked access to the album."""
    where = conditions(
        viewer_library,
        Filter(
            favorite=flt.favorite,
            album_id=flt.album_id,
            q=flt.q,
            include_raw_pairs=flt.include_raw_pairs,
        ),
    )
    # Purge applies to trashed assets only, so this is already implied; it is said explicitly
    # because an asset marked for purge must never be listed, whatever changes later.
    where.append(Asset.purge_requested_at.is_(None))
    if flt.kind is not None:
        where.append(Asset.kind == flt.kind)
    if flt.taken_from is not None:
        where.append(Asset.taken_at_sort >= flt.taken_from)
    if flt.taken_to is not None:
        where.append(Asset.taken_at_sort < flt.taken_to)
    return where


def _flag(condition: ColumnElement[bool], bit: int) -> ColumnElement[int]:
    return case((condition, bit), else_=0)


def index_select(viewer_library: uuid.UUID, flt: IndexFilter):
    """One row per item, quantised in SQL exactly as ``make_row`` does in Python (a test checks
    they agree), so encoding 100 000 rows needs no per-row Python."""
    paired = case(
        (Asset.paired_with.is_(None), false()),
        else_=exists().where(_Partner.id == Asset.paired_with, _Partner.trashed_at.is_(None)),
    )
    foreign = Asset.library_id != viewer_library
    width = sql_cast(Asset.width, Float)
    height = sql_cast(Asset.height, Float)
    log2_ratio = func.ln(width / height) / math.log(2)
    aspect = case(
        (
            and_(Asset.width > 0, Asset.height > 0),
            func.least(
                65535,
                func.greatest(
                    1,
                    sql_cast(func.round(log2_ratio * ASPECT_SCALE), Integer) + ASPECT_BIAS,
                ),
            ),
        ),
        else_=0,
    )
    color = Asset.dominant_color
    rgb = (
        (func.get_byte(color, 0).op(">>")(3).op("<<")(11))
        .op("|")(func.get_byte(color, 1).op(">>")(2).op("<<")(5))
        .op("|")(func.get_byte(color, 2).op(">>")(3))
    )
    color565 = case((func.length(color) == 3, func.greatest(rgb, 1)), else_=0)
    preview = case(
        *(
            (Asset.preview_status == status, code << PREVIEW_SHIFT)
            for status, code in PREVIEW_CODES.items()
        ),
        else_=0,
    )
    flags = (
        preview
        + _flag(Asset.kind == "video", FLAG_VIDEO)
        + _flag(and_(Asset.favorite.is_(True), Asset.library_id == viewer_library), FLAG_FAVORITE)
        + _flag(Asset.is_raw.is_(True), FLAG_RAW)
        + _flag(paired, FLAG_PAIR)
        + _flag(foreign, FLAG_FOREIGN)
    )
    return (
        select(
            func.uuid_send(Asset.id, type_=LargeBinary),
            sql_cast(extract("epoch", Asset.taken_at_sort) * 1_000_000, BigInteger),
            aspect,
            color565,
            flags,
            func.coalesce(Asset.duration_ms, 0),
        )
        .where(and_(*index_conditions(viewer_library, flt)))
        .order_by(Asset.taken_at_sort.desc(), Asset.id.desc())
    )


async def index_rows(
    db: AsyncSession, viewer_library: uuid.UUID, flt: IndexFilter
) -> list[IndexTuple]:
    result = await db.execute(index_select(viewer_library, flt))
    return cast("list[IndexTuple]", list(result))


async def scope_libraries(
    db: AsyncSession, viewer_library: uuid.UUID, album_id: uuid.UUID | None
) -> list[uuid.UUID]:
    """The libraries whose changes can alter the result: the viewer's, and for an album its
    owner's and every recipient's (contributors add assets of their own library)."""
    libraries = {viewer_library}
    if album_id is not None:
        album_library = await db.scalar(select(Album.library_id).where(Album.id == album_id))
        if album_library is not None:
            libraries.add(album_library)
        recipients = await db.scalars(
            select(Library.id)
            .join(AlbumShare, AlbumShare.user_id == Library.owner_id)
            .where(AlbumShare.album_id == album_id)
        )
        libraries.update(recipients)
    return sorted(libraries)


async def sequences(db: AsyncSession, libraries: Sequence[uuid.UUID]) -> dict[uuid.UUID, int]:
    rows = await db.execute(
        select(LibrarySequence.library_id, LibrarySequence.last_seq).where(
            LibrarySequence.library_id.in_(list(libraries))
        )
    )
    found = {lib: int(seq) for lib, seq in rows}
    return {lib: found.get(lib, 0) for lib in libraries}


def index_etag(viewer_library: uuid.UUID, flt: IndexFilter, seqs: dict[uuid.UUID, int]) -> str:
    """Strong validator: the format version, the viewer, the filter and the change sequence of
    every library in scope. Any committed change to an asset, a video or an album membership in
    those libraries moves a sequence, so an equal ETag means an equal payload."""
    material = json.dumps(
        [
            VERSION,
            str(viewer_library),
            flt.canonical(),
            [[str(lib), seq] for lib, seq in sorted(seqs.items())],
        ],
        separators=(",", ":"),
    )
    return "tl1-" + hashlib.sha256(material.encode()).hexdigest()[:32]
