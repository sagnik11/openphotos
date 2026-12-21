"""ISO base media file format (MP4, MOV, 3GP, HEIC, AVIF): a bounded box reader.

Boxes are walked with ranged reads, so a ``moov`` at the end of a multi-gigabyte file costs a
handful of 16-byte reads plus the ``moov`` itself. ``read(offset, length)`` returns at most
``length`` bytes (fewer at the end of the file). Limits: at most ``MAX_TOP_LEVEL`` top-level
boxes, a ``moov``/``meta`` larger than ``MAX_BOX_READ`` is ignored, nesting depth is capped, and
every box size is validated against its parent. Malformed boxes end the walk; they never raise
out of ``probe``.
"""

import math
import re
import struct
from collections.abc import Awaitable, Callable, Iterator
from dataclasses import dataclass, field
from typing import Any

from openphotos.media.dates import (
    Stamp,
    from_qt_seconds,
    parse_iso_datetime,
)

Reader = Callable[[int, int], Awaitable[bytes]]

MAX_TOP_LEVEL = 256
MAX_BOX_READ = 32 * 1024 * 1024
MAX_ITEM_READ = 4 * 1024 * 1024
MAX_CHILDREN = 4096
MAX_DEPTH = 8
MAX_TRACKS = 32

CODEC_NAMES = {
    b"avc1": "h264",
    b"avc3": "h264",
    b"hvc1": "hevc",
    b"hev1": "hevc",
    b"av01": "av1",
    b"vp09": "vp9",
    b"vp08": "vp8",
    b"mp4v": "mpeg4",
    b"jpeg": "mjpeg",
    b"apch": "prores",
    b"apcn": "prores",
    b"apcs": "prores",
    b"apco": "prores",
    b"ap4h": "prores",
}


@dataclass(frozen=True, slots=True)
class Box:
    type: bytes
    start: int  # offset of the box header
    body: int  # offset of the first body byte
    end: int  # offset just past the box


def iter_boxes(data: bytes, start: int = 0, end: int | None = None) -> Iterator[Box]:
    """Child boxes of ``data[start:end]``. Stops at the first malformed header."""
    stop = len(data) if end is None else min(end, len(data))
    pos, count = start, 0
    while pos + 8 <= stop and count < MAX_CHILDREN:
        count += 1
        size, kind = struct.unpack_from(">I4s", data, pos)
        header = 8
        if size == 1:
            if pos + 16 > stop:
                return
            size = struct.unpack_from(">Q", data, pos + 8)[0]
            header = 16
        elif size == 0:
            size = stop - pos
        if size < header or pos + size > stop:
            return
        yield Box(kind, pos, pos + header, pos + size)
        pos += size


def _find(data: bytes, parent: Box, kind: bytes) -> Box | None:
    return next((b for b in iter_boxes(data, parent.body, parent.end) if b.type == kind), None)


async def top_level(read: Reader, size: int) -> list[Box]:
    """Top-level box headers of the file (bodies are not read)."""
    boxes: list[Box] = []
    pos = 0
    while pos + 8 <= size and len(boxes) < MAX_TOP_LEVEL:
        head = await read(pos, 16)
        if len(head) < 8:
            break
        length, kind = struct.unpack_from(">I4s", head)
        header = 8
        if length == 1:
            if len(head) < 16:
                break
            length = struct.unpack_from(">Q", head, 8)[0]
            header = 16
        elif length == 0:
            length = size - pos
        if length < header or pos + length > size:
            # A truncated last box (an interrupted recording) still tells us where it starts.
            if length >= header and pos + length > size:
                boxes.append(Box(kind, pos, pos + header, size))
            break
        boxes.append(Box(kind, pos, pos + header, pos + length))
        pos += length
    return boxes


# --- QuickTime / MP4 ---------------------------------------------------------------------------


@dataclass
class VideoInfo:
    duration_ms: int | None = None
    width: int | None = None
    height: int | None = None
    codec: str | None = None
    has_audio: bool | None = None
    creation_utc: Any = None  # aware datetime
    creation_local: Stamp | None = None
    gps: tuple[float, float, float | None] | None = None
    make: str | None = None
    model: str | None = None
    raw: dict[str, Any] = field(default_factory=dict)


def _u(data: bytes, fmt: str, pos: int) -> tuple[Any, ...] | None:
    size = struct.calcsize(fmt)
    if pos < 0 or pos + size > len(data):
        return None
    return struct.unpack_from(fmt, data, pos)


def _mvhd(data: bytes, box: Box, info: VideoInfo) -> None:
    body = box.body
    if (v := _u(data, ">B", body)) is None:
        return
    got = _u(data, ">QQIQ" if v[0] == 1 else ">IIII", body + 4)
    if got is None:
        return
    created, _modified, timescale, duration = got
    when = from_qt_seconds(int(created))
    if when is not None:
        info.creation_utc = when
    if timescale and duration < (1 << 62):
        ms = duration * 1000 / timescale
        if math.isfinite(ms) and ms < 2**31:
            info.duration_ms = int(ms)
    info.raw["mvhd"] = {"creation": created, "timescale": timescale, "duration": duration}


def _tkhd(data: bytes, box: Box) -> tuple[int, int, int, int] | None:
    """(width, height, rotation degrees, creation seconds) of a track header."""
    body = box.body
    if (v := _u(data, ">B", body)) is None:
        return None
    version = v[0]
    created = _u(data, ">Q" if version == 1 else ">I", body + 4)
    matrix_at = body + (52 if version == 1 else 40)
    matrix = _u(data, ">9i", matrix_at)
    dims = _u(data, ">II", matrix_at + 36)
    if matrix is None or dims is None or created is None:
        return None
    a, b = matrix[0], matrix[1]
    rotation = round(math.degrees(math.atan2(b, a))) % 360 if (a or b) else 0
    return dims[0] >> 16, dims[1] >> 16, rotation, int(created[0])


def _track(data: bytes, trak: Box, info: VideoInfo) -> None:
    mdia = _find(data, trak, b"mdia")
    tkhd = _find(data, trak, b"tkhd")
    if mdia is None:
        return
    hdlr = _find(data, mdia, b"hdlr")
    handler = data[hdlr.body + 8 : hdlr.body + 12] if hdlr else b""
    if handler == b"soun":
        info.has_audio = True
        return
    if handler != b"vide" or info.codec is not None:
        return
    if tkhd is not None and (t := _tkhd(data, tkhd)):
        width, height, rotation, created = t
        if rotation in (90, 270):
            width, height = height, width
        info.width, info.height = width or None, height or None
        if info.creation_utc is None and (when := from_qt_seconds(created)):
            info.creation_utc = when
    minf = _find(data, mdia, b"minf")
    stbl = _find(data, minf, b"stbl") if minf else None
    stsd = _find(data, stbl, b"stsd") if stbl else None
    if stsd is not None:
        entry = _u(data, ">I4s", stsd.body + 8)
        if entry:
            info.codec = CODEC_NAMES.get(entry[1], entry[1].decode("latin-1").strip() or None)
    if info.codec is None:
        info.codec = "unknown"


def _text(data: bytes) -> str:
    return data.split(b"\x00", 1)[0].decode("utf-8", "replace").strip()[:1024]


_ISO6709 = re.compile(r"^([+-]\d{1,3}(?:\.\d+)?)([+-]\d{1,3}(?:\.\d+)?)([+-]\d+(?:\.\d+)?)?")


def parse_iso6709(text: str) -> tuple[float, float, float | None] | None:
    """``+37.5090-122.3330+010.000/`` (decimal degrees form) -> (lat, lon, alt)."""
    m = _ISO6709.match(text.strip())
    if not m:
        return None
    lat, lon = float(m[1]), float(m[2])
    if abs(lat) > 90 or abs(lon) > 180 or (lat == 0 and lon == 0):
        return None
    alt = float(m[3]) if m[3] else None
    return lat, lon, alt if alt is None or abs(alt) < 100_000 else None


def _meta_children(data: bytes, meta: Box) -> tuple[int, int]:
    """Body range of a ``meta`` box; QuickTime writes it without the 4 version/flags bytes."""
    full_box = data[meta.body : meta.body + 4] == b"\x00\x00\x00\x00"
    start = meta.body + 4 if full_box else meta.body
    return start, meta.end


def _mdta_items(data: bytes, meta: Box, info: VideoInfo) -> None:
    start, end = _meta_children(data, meta)
    keys: list[str] = []
    ilst: Box | None = None
    for child in iter_boxes(data, start, end):
        if child.type == b"keys":
            count = _u(data, ">I", child.body + 4)
            pos = child.body + 8
            for _ in range(min(count[0] if count else 0, 256)):
                head = _u(data, ">I4s", pos)
                if head is None or head[0] < 8:
                    break
                keys.append(_text(data[pos + 8 : pos + head[0]]))
                pos += head[0]
        elif child.type == b"ilst":
            ilst = child
    if ilst is None:
        return
    for item in iter_boxes(data, ilst.body, ilst.end):
        index = struct.unpack(">I", item.type)[0]
        if not (1 <= index <= len(keys)):
            continue
        leaf = _find(data, item, b"data")
        if leaf is None or leaf.end - leaf.body < 8:
            continue
        value = _text(data[leaf.body + 8 : leaf.end])
        key = keys[index - 1]
        info.raw.setdefault("keys", {})[key] = value
        if key == "com.apple.quicktime.creationdate":
            info.creation_local = parse_iso_datetime(value)
        elif key == "com.apple.quicktime.location.ISO6709":
            info.gps = parse_iso6709(value) or info.gps
        elif key == "com.apple.quicktime.make":
            info.make = value or None
        elif key == "com.apple.quicktime.model":
            info.model = value or None


def parse_moov(data: bytes, moov: Box) -> VideoInfo:
    """Read what we need from a ``moov`` box that lies in ``data``."""
    info = VideoInfo()
    tracks = 0
    for child in iter_boxes(data, moov.body, moov.end):
        try:
            if child.type == b"mvhd":
                _mvhd(data, child, info)
            elif child.type == b"trak" and tracks < MAX_TRACKS:
                tracks += 1
                _track(data, child, info)
            elif child.type == b"meta":
                _mdta_items(data, child, info)
            elif child.type == b"udta":
                for leaf in iter_boxes(data, child.body, child.end):
                    if leaf.type == b"\xa9xyz" and leaf.end - leaf.body > 4:
                        info.gps = parse_iso6709(_text(data[leaf.body + 4 : leaf.end])) or info.gps
                    elif leaf.type == b"meta":
                        _mdta_items(data, leaf, info)
        except (struct.error, ValueError, OverflowError):
            continue
    if info.has_audio is None and info.codec is not None:
        info.has_audio = False
    return info


# --- HEIC / AVIF -------------------------------------------------------------------------------


@dataclass
class HeifInfo:
    exif: bytes | None = None  # a TIFF structure
    xmp: bytes | None = None
    width: int | None = None
    height: int | None = None
    rotation: int = 0  # irot: counter-clockwise quarter turns


@dataclass
class _Item:
    kind: bytes
    mime: str = ""
    method: int = 0
    base: int = 0
    extents: list[tuple[int, int]] = field(default_factory=list)


def _iinf(data: bytes, box: Box) -> dict[int, _Item]:
    items: dict[int, _Item] = {}
    version = data[box.body] if box.body < len(data) else 0
    count_at = box.body + 4
    if version == 0:
        got = _u(data, ">H", count_at)
        first = count_at + 2
    else:
        got = _u(data, ">I", count_at)
        first = count_at + 4
    if got is None:
        return items
    for infe in iter_boxes(data, first, box.end):
        if infe.type != b"infe" or len(items) >= MAX_CHILDREN:
            continue
        v = data[infe.body]
        pos = infe.body + 4
        if v < 2:
            continue
        if v == 2:
            head = _u(data, ">HH4s", pos)
            pos += 8
        else:
            head = _u(data, ">IH4s", pos)
            pos += 10
        if head is None:
            continue
        item = _Item(head[2])
        if head[2] == b"mime":
            parts = data[pos : infe.end].split(b"\x00")
            item.mime = parts[1].decode("latin-1") if len(parts) > 1 else ""
        items[head[0]] = item
    return items


def _iloc(data: bytes, box: Box, items: dict[int, _Item]) -> None:
    version = data[box.body]
    sizes = _u(data, ">BB", box.body + 4)
    if sizes is None:
        return
    off_size, len_size = sizes[0] >> 4, sizes[0] & 15
    base_size, idx_size = sizes[1] >> 4, (sizes[1] & 15) if version in (1, 2) else 0
    pos = box.body + 6
    if version < 2:
        got = _u(data, ">H", pos)
        pos += 2
    else:
        got = _u(data, ">I", pos)
        pos += 4
    if got is None or any(s not in (0, 4, 8) for s in (off_size, len_size, base_size)):
        return

    def num(width: int) -> int | None:
        nonlocal pos
        if width == 0:
            return 0
        field_ = _u(data, ">I" if width == 4 else ">Q", pos)
        pos += width
        return None if field_ is None else int(field_[0])

    for _ in range(min(got[0], MAX_CHILDREN)):
        ident = _u(data, ">H" if version < 2 else ">I", pos)
        if ident is None:
            return
        pos += 2 if version < 2 else 4
        method = 0
        if version in (1, 2):
            m = _u(data, ">H", pos)
            pos += 2
            method = (m[0] & 15) if m else 0
        pos += 2  # data_reference_index
        base = num(base_size)
        extents = _u(data, ">H", pos)
        pos += 2
        if base is None or extents is None:
            return
        spans: list[tuple[int, int]] = []
        for _e in range(min(extents[0], 64)):
            if idx_size:
                num(idx_size)
            offset, length = num(off_size), num(len_size)
            if offset is None or length is None:
                return
            spans.append((offset, length))
        item = items.get(ident[0])
        if item is not None:
            item.method, item.base, item.extents = method, base, spans


async def _item_bytes(
    read: Reader, item: _Item, idat: bytes | None, limit: int = MAX_ITEM_READ
) -> bytes | None:
    chunks: list[bytes] = []
    total = 0
    for offset, length in item.extents:
        length = min(length, limit - total)
        if length <= 0:
            break
        if item.method == 1:
            if idat is None:
                return None
            chunk = idat[item.base + offset : item.base + offset + length]
        elif item.method == 0:
            chunk = await read(item.base + offset, length)
        else:
            return None
        chunks.append(chunk)
        total += len(chunk)
    return b"".join(chunks) if chunks else None


async def read_heif(read: Reader, meta: Box) -> HeifInfo:
    """Exif/XMP items, dimensions and rotation from a HEIC/AVIF ``meta`` box."""
    info = HeifInfo()
    if meta.end - meta.start > MAX_BOX_READ:
        return info
    data = await read(meta.start, meta.end - meta.start)
    if len(data) != meta.end - meta.start:
        return info
    box = Box(b"meta", 0, meta.body - meta.start + 4, len(data))  # past version/flags
    items: dict[int, _Item] = {}
    idat: bytes | None = None
    iprp: Box | None = None
    for child in iter_boxes(data, box.body, box.end):
        if child.type == b"iinf":
            items = _iinf(data, child)
        elif child.type == b"idat":
            idat = data[child.body : child.end]
        elif child.type == b"iprp":
            iprp = child
    for child in iter_boxes(data, box.body, box.end):
        if child.type == b"iloc":
            _iloc(data, child, items)
    if iprp is not None:
        ipco = _find(data, iprp, b"ipco")
        if ipco is not None:
            best = 0
            for prop in iter_boxes(data, ipco.body, ipco.end):
                if prop.type == b"ispe" and (d := _u(data, ">II", prop.body + 4)):
                    if d[0] * d[1] > best and d[0] < 2**24 and d[1] < 2**24:
                        best, info.width, info.height = d[0] * d[1], d[0], d[1]
                elif prop.type == b"irot" and prop.body < len(data):
                    info.rotation = data[prop.body] & 3
    for item in items.values():
        if item.kind == b"Exif" and info.exif is None:
            payload = await _item_bytes(read, item, idat)
            if payload and len(payload) > 4:
                skip = struct.unpack_from(">I", payload)[0]
                if skip <= len(payload) - 4:
                    info.exif = payload[4 + skip :]
        elif (
            item.kind == b"mime"
            and info.xmp is None
            and ("xmp" in item.mime.lower() or item.mime == "application/rdf+xml")
        ):
            info.xmp = await _item_bytes(read, item, idat, 256 * 1024)
    return info


# --- Probe -------------------------------------------------------------------------------------


@dataclass
class BmffResult:
    brand: bytes | None = None
    video: VideoInfo | None = None
    heif: HeifInfo | None = None
    crx: dict[bytes, bytes] = field(default_factory=dict)  # Canon CR3 CMT1..CMT4 boxes
    errors: list[str] = field(default_factory=list)


async def probe(read: Reader, size: int) -> BmffResult:
    """Walk the top-level boxes and parse ``moov`` (video) and ``meta`` (HEIC/AVIF)."""
    result = BmffResult()
    boxes = await top_level(read, size)
    for box in boxes:
        if box.type == b"ftyp":
            result.brand = (await read(box.body, 4))[:4] or None
    for box in boxes:
        if box.type == b"moov" and result.video is None:
            if box.end - box.start > MAX_BOX_READ:
                result.errors.append("moov box too large to read")
                continue
            data = await read(box.start, box.end - box.start)
            if len(data) != box.end - box.start:
                result.errors.append("moov box is truncated")
                continue
            moov = Box(b"moov", 0, box.body - box.start, len(data))
            result.video = parse_moov(data, moov)
            result.crx = crx_metadata(data, moov)
        elif box.type == b"meta" and result.heif is None:
            result.heif = await read_heif(read, box)
    return result


# --- Canon CR3 ---------------------------------------------------------------------------------

CANON_UUID = bytes.fromhex("85c0b687820f11e08111f4ce462b6a48")
CMT_LIMIT = 1024 * 1024


def crx_metadata(data: bytes, moov: Box) -> dict[bytes, bytes]:
    """The ``CMT1``..``CMT4`` boxes of a CR3's Canon ``uuid`` box inside ``moov``: CMT1 is a TIFF
    structure with IFD0, CMT2 one whose first IFD is the Exif IFD, CMT3 the Canon MakerNote and
    CMT4 a GPS IFD. Each is at most ``CMT_LIMIT`` bytes; unknown or malformed boxes are skipped."""
    out: dict[bytes, bytes] = {}
    for box in iter_boxes(data, moov.body, moov.end):
        if box.type != b"uuid" or data[box.body : box.body + 16] != CANON_UUID:
            continue
        for cmt in iter_boxes(data, box.body + 16, box.end):
            wanted = cmt.type in (b"CMT1", b"CMT2", b"CMT3", b"CMT4") and cmt.type not in out
            if wanted and cmt.end - cmt.body <= CMT_LIMIT:
                out[cmt.type] = data[cmt.body : cmt.end]
    return out
