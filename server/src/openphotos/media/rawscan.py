"""Find the embedded JPEG previews of a RAW file, plus its orientation and sensor size (OP-027).

Most RAW files carry one or more full JPEGs the camera rendered: that is what the camera's own
screen shows, it matches the maker's colour, and reading it is far cheaper than demosaicing. This
module locates them without decoding anything, through a ``Source`` that reads byte ranges. On
the server the source is a window onto the decrypting object store, so finding and reading the
preview of a 100 MB RAW costs a few megabytes of I/O (``AsyncRangeSource``); in the decoder child
it is the file itself (``BytesSource``).

* TIFF-based files (DNG, NEF, NRW, CR2, ARW, SR2, ORF, RW2, PEF, SRW, 3FR, IIQ, ERF, KDC, DCR,
  RWL, MOS): the IFD tree (IFD0, the IFD chain, SubIFDs) is walked for ``JPEGInterchangeFormat``
  pointers, JPEG-compressed strips of non-raw IFDs, and Panasonic's ``JpgFromRaw`` tag;
* Fuji RAF: the JPEG offset and length in the fixed header;
* Canon CR3: the ``PRVW`` box of the Canon ``uuid`` box, and the first sample of every track
  whose data is a baseline or progressive JPEG (the full-size preview lives in ``mdat``);
* anything else (CRW, MRW, X3F and makers whose preview hides in a MakerNote): no candidates
  here; the decoder child asks LibRaw.

It is pure Python (memory safe) and bounded on hostile input: IFD count, entry count, box count,
segment count, bytes read; nothing raises, a malformed structure yields what was found before it.
A candidate is only reported when its offset and length lie inside the file and its start of
frame says baseline, extended or progressive Huffman JPEG (lossless JPEG, which RAW sensor data
uses, is refused). The JPEG is then decoded in the sandbox like any other image.
"""

import asyncio
import struct
from collections.abc import Callable, Coroutine
from dataclasses import dataclass, field
from typing import Any, Protocol

from openphotos.media import bmff, tiff

MAX_IFDS = 24
MAX_ENTRIES = 512
MAX_SUB_IFDS = 16
MAX_TRACKS = 16
MAX_JPEG_SEGMENTS = 64
MAX_MOOV = 8 * 1024 * 1024
MAX_PREVIEW_BYTES = 128 * 1024 * 1024
PAGE = 256 * 1024
MAX_PAGES = 64
HEAD_BYTES = 2 * 1024 * 1024

_TIFF_MAGIC = (42, 0x4F52, 0x5352, 0x55)  # TIFF, Olympus ORF (two variants), Panasonic RW2
_CFA_PHOTOMETRIC = (32803, 34892)  # CFA and LinearRaw: sensor data, not a picture
_JPEG_SOF = {0xC0, 0xC1, 0xC2}  # baseline, extended sequential, progressive
_PRVW_UUID = bytes.fromhex("eaf42b5e1c984b88b9fbb7dc406e4d16")
_ORDERS = {b"II": "<", b"MM": ">"}

FORMATS = ("tiff", "raf", "cr3", "crw", "mrw", "x3f")


class Source(Protocol):
    size: int

    def read(self, offset: int, length: int) -> bytes:
        """Up to ``length`` bytes at ``offset``, clamped to the file; ``b""`` outside it."""
        ...


class BytesSource:
    """A ``Source`` over anything sliceable that yields bytes: ``bytes``, ``mmap``."""

    def __init__(self, data: Any) -> None:
        self.data = data
        self.size = len(data)

    def read(self, offset: int, length: int) -> bytes:
        if offset < 0 or length <= 0 or offset >= self.size:
            return b""
        return bytes(self.data[offset : offset + min(length, self.size - offset)])


class AsyncRangeSource:
    """A ``Source`` over ``read(offset, length)`` coroutines, for use from a worker thread
    (``asyncio.to_thread``): each page of ``PAGE`` bytes is fetched once, at most ``MAX_PAGES``
    are kept, and ``bytes_read`` counts what was fetched."""

    def __init__(
        self,
        read: Callable[[int, int], Coroutine[Any, Any, bytes]],
        size: int,
        loop: asyncio.AbstractEventLoop,
    ) -> None:
        self._read, self.size, self._loop = read, size, loop
        self._pages: dict[int, bytes] = {}
        self.bytes_read = 0

    def _fetch(self, offset: int, length: int) -> bytes:
        data = asyncio.run_coroutine_threadsafe(self._read(offset, length), self._loop).result()
        self.bytes_read += len(data)
        return data

    def _page(self, index: int) -> bytes:
        page = self._pages.get(index)
        if page is None:
            if len(self._pages) >= MAX_PAGES:
                self._pages.pop(next(iter(self._pages)))
            start = index * PAGE
            page = self._fetch(start, min(PAGE, self.size - start))
            self._pages[index] = page
        return page

    def read(self, offset: int, length: int) -> bytes:
        if offset < 0 or length <= 0 or offset >= self.size:
            return b""
        length = min(length, self.size - offset)
        if length > 2 * PAGE:  # a large block (the preview itself): one ranged read
            return self._fetch(offset, length)
        out = bytearray()
        pos, end = offset, offset + length
        while pos < end:
            page = self._page(pos // PAGE)
            lo = pos - (pos // PAGE) * PAGE
            chunk = page[lo : lo + (end - pos)]
            if not chunk:
                break
            out += chunk
            pos += len(chunk)
        return bytes(out)


@dataclass(frozen=True, slots=True)
class Preview:
    offset: int
    length: int
    width: int
    height: int
    where: str  # for logs and tests: ifd0, subifd, jpeg-from-raw, raf, prvw, track

    @property
    def long_edge(self) -> int:
        return max(self.width, self.height)

    @property
    def pixels(self) -> int:
        return self.width * self.height


@dataclass
class RawScan:
    format: str
    previews: list[Preview] = field(default_factory=list)
    orientation: int | None = None  # EXIF orientation the RAW itself carries
    width: int | None = None  # sensor image as stored, before orientation
    height: int | None = None

    def best(self) -> Preview | None:
        return max(self.previews, key=lambda p: p.pixels, default=None)


def hint_of(scan: RawScan) -> dict[str, int | None]:
    """What the decoder child needs to orient and size an embedded preview of this RAW."""
    return {"orientation": scan.orientation, "width": scan.width, "height": scan.height}


def sniff_raw(data: bytes) -> str | None:
    """The RAW family named by the magic bytes (one of ``FORMATS``), or None."""
    head = data[:16]
    if len(head) >= 8 and head[:2] in _ORDERS:
        magic = struct.unpack_from(_ORDERS[head[:2]] + "H", head, 2)[0]
        if magic in _TIFF_MAGIC:
            return "tiff"
        if head[6:14] == b"HEAPCCDR":
            return "crw"
    if head.startswith(b"FUJIFILMCCD-RAW"):
        return "raf"
    if head[4:12] == b"ftypcrx ":
        return "cr3"
    if head[:4] == b"\x00MRM":
        return "mrw"
    if head[:4] == b"FOVb":
        return "x3f"
    return None


def jpeg_size(src: Source, offset: int, length: int) -> tuple[int, int] | None:
    """(width, height) of the JPEG at ``offset`` when it starts with SOI, its first frame header
    is baseline, extended or progressive, and ``length`` bytes fit in the file."""
    end = offset + length
    if length < 4 or offset < 0 or end > src.size or src.read(offset, 3) != b"\xff\xd8\xff":
        return None
    pos = offset + 2
    for _ in range(MAX_JPEG_SEGMENTS):
        head = src.read(pos, 4)
        if len(head) < 4 or head[0] != 0xFF or pos + 4 > end:
            return None
        marker = head[1]
        if marker == 0xFF:
            pos += 1
            continue
        if marker in (0x01, 0x00) or 0xD0 <= marker <= 0xD8:
            pos += 2
            continue
        seg = struct.unpack(">H", head[2:4])[0]
        if seg < 2:
            return None
        if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):  # a frame header
            frame = src.read(pos + 5, 4)
            if marker not in _JPEG_SOF or len(frame) < 4:
                return None
            height, width = struct.unpack(">HH", frame)
            return (width, height) if width and height else None
        if marker == 0xDA:
            return None
        pos += 2 + seg
    return None


def _add(scan: RawScan, src: Source, offset: int, length: int, where: str) -> None:
    if any(p.offset == offset for p in scan.previews) or len(scan.previews) >= 16:
        return
    if length > MAX_PREVIEW_BYTES:
        return
    size = jpeg_size(src, offset, length)
    if size is not None:
        scan.previews.append(Preview(offset, length, size[0], size[1], where))


# --- TIFF-based -----------------------------------------------------------------------------

_WIDTHS = {1: 1, 3: 2, 4: 4, 7: 1, 13: 4}
_CODES = {1: "B", 3: "H", 4: "I", 7: "B", 13: "I"}


class _Ifd:
    """The entries of one IFD: tag to (type, count, the 4 bytes of the value field)."""

    def __init__(self, src: Source, order: str, offset: int) -> None:
        self.src, self.order = src, order
        self.entries: dict[int, tuple[int, int, bytes]] = {}
        self.next_offset = 0
        if offset < 8 or offset + 2 > src.size:
            return
        count = min(struct.unpack(order + "H", src.read(offset, 2))[0], MAX_ENTRIES)
        block = src.read(offset + 2, 12 * count + 4)
        for i in range(min(count, len(block) // 12)):
            tag, typ, n = struct.unpack_from(order + "HHI", block, 12 * i)
            self.entries.setdefault(tag, (typ, n, block[12 * i + 8 : 12 * i + 12]))
        if len(block) >= 12 * count + 4:
            self.next_offset = struct.unpack_from(order + "I", block, 12 * count)[0]

    def ints(self, tag: int, limit: int = 16) -> list[int]:
        """Integer values (BYTE, SHORT, LONG) of ``tag``; ``[]`` when absent or not an integer."""
        entry = self.entries.get(tag)
        if entry is None:
            return []
        typ, n, raw = entry
        width = _WIDTHS.get(typ)
        if width is None or n <= 0:
            return []
        count = min(n, limit)
        if width * n <= 4:
            blob = raw
        else:
            pos = struct.unpack(self.order + "I", raw)[0]
            blob = self.src.read(pos, width * count)
        if len(blob) < width * count:
            return []
        return list(struct.unpack_from(f"{self.order}{count}{_CODES[typ]}", blob))

    def value_offset(self, tag: int) -> tuple[int, int] | None:
        """(offset, length) of a BYTE/UNDEFINED blob stored out of line (Panasonic JpgFromRaw)."""
        entry = self.entries.get(tag)
        if entry is None:
            return None
        typ, n, raw = entry
        if typ not in (1, 7) or n <= 4:
            return None
        return struct.unpack(self.order + "I", raw)[0], n


def _scan_tiff(src: Source) -> RawScan:
    scan = RawScan("tiff")
    order = _ORDERS[src.read(0, 2)]
    queue = [struct.unpack(order + "I", src.read(4, 4))[0]]
    seen: set[int] = set()
    sub_budget = MAX_SUB_IFDS
    best_cfa = (0, 0)
    ifd_index = 0
    while queue and len(seen) < MAX_IFDS:
        offset = queue.pop(0)
        if offset in seen:
            continue
        seen.add(offset)
        ifd = _Ifd(src, order, offset)
        if not ifd.entries:
            continue
        index, ifd_index = ifd_index, ifd_index + 1
        if index == 0:
            o = ifd.ints(0x0112, 1)
            if o and 1 <= o[0] <= 8:
                scan.orientation = o[0]
        photometric = (ifd.ints(0x0106, 1) or [0])[0]
        compression = (ifd.ints(0x0103, 1) or [0])[0]
        w, h = (ifd.ints(0x0100, 1) or [0])[0], (ifd.ints(0x0101, 1) or [0])[0]
        if photometric in _CFA_PHOTOMETRIC and w * h > best_cfa[0] * best_cfa[1]:
            best_cfa = (w, h)
        where = "ifd0" if index == 0 else "subifd"
        jif, jlen = ifd.ints(0x0201, 1), ifd.ints(0x0202, 1)
        if jif and jlen:
            _add(scan, src, jif[0], jlen[0], where)
        elif compression in (6, 7) and photometric not in _CFA_PHOTOMETRIC:
            offsets, counts = ifd.ints(0x0111, 2), ifd.ints(0x0117, 2)
            if len(offsets) == 1 and len(counts) == 1:  # one strip: a whole JPEG file
                _add(scan, src, offsets[0], counts[0], where)
        blob = ifd.value_offset(0x002E)  # Panasonic JpgFromRaw
        if blob is not None:
            _add(scan, src, blob[0], blob[1], "jpeg-from-raw")
        for sub in ifd.ints(0x014A, 8):
            if sub_budget > 0:
                sub_budget -= 1
                queue.append(sub)
        if ifd.next_offset:
            queue.append(ifd.next_offset)
    if best_cfa[0] and best_cfa[1] and max(best_cfa) < 2**24:
        scan.width, scan.height = best_cfa
    else:
        exif = tiff.parse_tiff(src.read(0, HEAD_BYTES)).get("Exif", {})
        x, y = exif.get("PixelXDimension"), exif.get("PixelYDimension")
        if isinstance(x, int) and isinstance(y, int) and 0 < x < 2**24 and 0 < y < 2**24:
            scan.width, scan.height = x, y
    return scan


# --- Fuji RAF -------------------------------------------------------------------------------


def _scan_raf(src: Source) -> RawScan:
    scan = RawScan("raf")
    head = src.read(84, 8)
    if len(head) == 8:
        offset, length = struct.unpack(">II", head)
        _add(scan, src, offset, length, "raf")
    return scan


# --- Canon CR3 ------------------------------------------------------------------------------


def _first_sample(data: bytes, stbl: bmff.Box) -> tuple[int, int] | None:
    """(offset, size) of the first sample of a track, from ``stsz`` and ``stco``/``co64``."""
    size = offset = None
    for box in bmff.iter_boxes(data, stbl.body, stbl.end):
        if box.type == b"stsz" and box.end - box.body >= 12:
            fixed, count = struct.unpack_from(">II", data, box.body + 4)
            if count:
                if fixed:
                    size = fixed
                elif box.end - box.body >= 16:
                    size = struct.unpack_from(">I", data, box.body + 12)[0]
        elif box.type in (b"stco", b"co64") and box.end - box.body >= 12:
            wide = box.type == b"co64"
            if struct.unpack_from(">I", data, box.body + 4)[0] and (
                box.end - box.body >= (16 if wide else 12)
            ):
                offset = struct.unpack_from(">Q" if wide else ">I", data, box.body + 8)[0]
    return (offset, size) if offset is not None and size else None


def _top_boxes(src: Source) -> list[tuple[bytes, int, int, int]]:
    """(type, start, body, end) of the top-level boxes, read header by header."""
    out = []
    pos = 0
    while pos + 8 <= src.size and len(out) < bmff.MAX_TOP_LEVEL:
        head = src.read(pos, 16)
        if len(head) < 8:
            break
        length, kind = struct.unpack_from(">I4s", head)
        header = 8
        if length == 1 and len(head) >= 16:
            length, header = struct.unpack_from(">Q", head, 8)[0], 16
        elif length == 0:
            length = src.size - pos
        if length < header or pos + length > src.size:
            break
        out.append((kind, pos, pos + header, pos + length))
        pos += length
    return out


def _descend(data: bytes, box: bmff.Box, path: tuple[bytes, ...]) -> bmff.Box | None:
    for kind in path:
        found = next((b for b in bmff.iter_boxes(data, box.body, box.end) if b.type == kind), None)
        if found is None:
            return None
        box = found
    return box


def _scan_cr3(src: Source) -> RawScan:
    scan = RawScan("cr3")
    for kind, start, body, end in _top_boxes(src):
        if kind == b"uuid" and src.read(body, 16) == _PRVW_UUID:
            inner = src.read(body + 16, 80)  # the PRVW box header, then a small header, then SOI
            if inner[4:8] == b"PRVW":
                soi = inner.find(b"\xff\xd8\xff", 8)
                if soi >= 0:
                    first = body + 16 + soi
                    _add(scan, src, first, end - first, "prvw")
        elif kind == b"moov" and end - start <= MAX_MOOV:
            data = src.read(start, end - start)
            moov = bmff.Box(b"moov", 0, body - start, len(data))
            cmt = bmff.crx_metadata(data, moov)
            exif = tiff.parse_tiff(cmt[b"CMT1"]) if b"CMT1" in cmt else {}
            o = exif.get("IFD0", {}).get("Orientation")
            if isinstance(o, int) and 1 <= o <= 8:
                scan.orientation = o
            exif2 = tiff.parse_tiff(cmt[b"CMT2"], root="Exif") if b"CMT2" in cmt else {}
            x = exif2.get("Exif", {}).get("PixelXDimension")
            y = exif2.get("Exif", {}).get("PixelYDimension")
            if isinstance(x, int) and isinstance(y, int) and 0 < x < 2**24 and 0 < y < 2**24:
                scan.width, scan.height = x, y
            tracks = 0
            for trak in bmff.iter_boxes(data, moov.body, moov.end):
                if trak.type != b"trak" or tracks >= MAX_TRACKS:
                    continue
                tracks += 1
                stbl = _descend(data, trak, (b"mdia", b"minf", b"stbl"))
                sample = _first_sample(data, stbl) if stbl else None
                if sample:
                    _add(scan, src, sample[0], sample[1], "track")
    return scan


def scan_raw(src: Source, kind: str | None = None) -> RawScan | None:
    """Scan ``src``; None when it is none of ``FORMATS``. Never raises."""
    kind = kind or sniff_raw(src.read(0, 16))
    if kind is None:
        return None
    try:
        if kind == "tiff":
            return _scan_tiff(src)
        if kind == "raf":
            return _scan_raf(src)
        if kind == "cr3":
            return _scan_cr3(src)
    except (struct.error, ValueError, IndexError, OverflowError, RecursionError, KeyError):
        pass
    return RawScan(kind)


# --- Which orientation to apply to an embedded JPEG -----------------------------------------


def choose_orientation(
    jpeg: tuple[int, int],
    jpeg_tag: int | None,
    raw_orientation: int | None,
    raw_size: tuple[int, int] | None,
) -> int:
    """The EXIF orientation to apply to the embedded JPEG's stored pixels.

    The JPEG may carry its own orientation tag, or carry none (``None``), and its pixels may
    already be rotated upright with the tag reset to 1. The RAW's own orientation (and its sensor
    shape) breaks the tie: the right candidate is the one that makes the picture the shape the RAW
    says it is. When the RAW's size is unknown, the JPEG's own tag wins, then the RAW's.
    """
    candidates = [c for c in (jpeg_tag, raw_orientation, 1) if c is not None]
    if raw_size is None or raw_size[0] == raw_size[1] or jpeg[0] == jpeg[1]:
        return candidates[0]
    expected_portrait = (raw_size[1] > raw_size[0]) != ((raw_orientation or 1) >= 5)

    def portrait(orientation: int) -> bool:
        return (jpeg[1] > jpeg[0]) != (orientation >= 5)

    for orientation in candidates:
        if portrait(orientation) == expected_portrait:
            return orientation
    return candidates[0]
