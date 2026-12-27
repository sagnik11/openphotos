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

import binascii
import gzip
import hashlib
import json
import math
import struct
import sys
import uuid
from array import array
from collections.abc import Sequence
from typing import Any, NamedTuple, cast

from sqlalchemy import (
    BigInteger,
    ColumnElement,
    Float,
    Integer,
    LargeBinary,
    Text,
    TypeDecorator,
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
from openphotos.library.filters import DEFAULT_SORT, Filter, conditions, no_jit, sort_spec
from openphotos.library.listing import last_seq, seq_of
from openphotos.library.order import ALBUM_SORT, in_album_order

MAGIC = b"OPTL"
VERSION = 1
# Which photos the location filters may match (``filters.location_visible``). Part of the ETag: a
# client that holds an index made under an older rule must not be told it is still current.
LOCATION_RULE = 4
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


class _Base64(TypeDecorator[bytes]):
    """Bytes that travel as base64: as themselves they would be hex digits, half as long again. An
    index has one id for every photo, and with the database far away its size counts
    (``rows._COLUMNS``)."""

    impl = Text
    cache_ok = True

    def process_result_value(self, value: Any, dialect: Any) -> bytes | None:
        return None if value is None else binascii.a2b_base64(value)


def _flag(condition: ColumnElement[bool], bit: int) -> ColumnElement[int]:
    return case((condition, bit), else_=0)


def index_select(viewer_library: uuid.UUID, flt: Filter, sort: str = DEFAULT_SORT):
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
    # The album's manual order keeps the capture time as its key: its items are not in key order.
    spec = sort_spec(DEFAULT_SORT if sort == ALBUM_SORT else sort)
    # The key the client groups by: the capture wall clock, or for the upload orders the upload
    # time (UTC epoch microseconds). See "Timeline index" in server/README.md.
    key = Asset.uploaded_at if spec.kind == "uploaded" else Asset.taken_at_sort
    query = select(
        func.encode(func.uuid_send(Asset.id, type_=LargeBinary), "base64", type_=_Base64),
        sql_cast(extract("epoch", key) * 1_000_000, BigInteger),
        aspect,
        color565,
        flags,
        func.coalesce(Asset.duration_ms, 0),
    ).where(and_(*conditions(viewer_library, flt)))
    if sort == ALBUM_SORT:
        if flt.album_id is None:  # the route answers 422 before this
            raise ValueError("album order needs exactly one album")
        return in_album_order(query, flt.album_id)
    return query.order_by(*spec.order_by())


async def index_rows(
    db: AsyncSession, viewer_library: uuid.UUID, flt: Filter, sort: str = DEFAULT_SORT
) -> list[IndexTuple]:
    await no_jit(db)
    result = await db.execute(index_select(viewer_library, flt, sort))
    return cast("list[IndexTuple]", list(result))


async def index_rows_and_seq(
    db: AsyncSession, viewer_library: uuid.UUID, flt: Filter, sort: str = DEFAULT_SORT
) -> tuple[list[IndexTuple], int]:
    """``index_rows`` and the library's ``last_seq``, as of the same moment and in one statement
    (``listing.rows_and_seq``, which says why an empty answer is read again)."""
    await no_jit(db)
    statement = index_select(viewer_library, flt, sort).add_columns(seq_of(viewer_library))
    read = list(await db.execute(statement))
    if not read:
        seq = await last_seq(db, viewer_library)
        read = list(await db.execute(statement))
        if not read:
            return [], seq
    return cast("list[IndexTuple]", [tuple(row[:-1]) for row in read]), int(read[0][-1] or 0)


async def scope_libraries(
    db: AsyncSession,
    viewer_library: uuid.UUID,
    album_ids: Sequence[uuid.UUID],
    others: Sequence[uuid.UUID] = (),
) -> list[uuid.UUID]:
    """The libraries whose changes can alter the result: the viewer's, for albums their owners'
    and every recipient's (contributors add assets of their own library), and else ``others``,
    those of the shared library."""
    libraries = {viewer_library}
    if not album_ids:
        libraries.update(others)
    if album_ids:
        owners = await db.scalars(select(Album.library_id).where(Album.id.in_(list(album_ids))))
        libraries.update(owners)
        recipients = await db.scalars(
            select(Library.id)
            .join(AlbumShare, AlbumShare.user_id == Library.owner_id)
            .where(AlbumShare.album_id.in_(list(album_ids)))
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


def index_etag(
    viewer_library: uuid.UUID,
    flt: Filter,
    seqs: dict[uuid.UUID, int],
    sort: str = DEFAULT_SORT,
    grants: Sequence[tuple[str, str]] = (),
) -> str:
    """Strong validator: the format version, the location rule, the viewer, the filter, whose
    locations the viewer may know (``sharing.location.grants_of``) and the change sequence of
    every library in scope. Any committed change to an asset, a video or an
    album membership in those libraries moves a sequence, so an equal ETag means an equal
    payload."""
    material = json.dumps(
        [
            VERSION,
            LOCATION_RULE,
            str(viewer_library),
            flt.canonical(),
            sort,
            [[str(lib), seq] for lib, seq in sorted(seqs.items())],
            [list(grant) for grant in grants],
        ],
        separators=(",", ":"),
    )
    return "tl1-" + hashlib.sha256(material.encode()).hexdigest()[:32]
