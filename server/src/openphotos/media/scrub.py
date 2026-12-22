"""Take the location out of a file without rewriting it (OP-063, 07-map-and-places.md section 8).

``plan(src)`` reads a file through a ``Source`` (byte ranges, so a 100 MB RAW or a multi-gigabyte
video is never held in memory) and returns *patches*: spans of the file and the bytes to put there
instead. Applying them (``apply``) to the decrypted stream gives the copy a recipient downloads.

Everything is overwritten **in place** and nothing moves, so the copy is exactly as long as the
original. That keeps ``Content-Length``, ``Range`` and the size of a ZIP exact, keeps every
absolute offset in MakerNotes, RAW files and videos valid, and leaves the compressed picture byte
for byte what it was.

What is taken out:

* EXIF/TIFF (JPEG, TIFF, TIFF-based RAW, HEIF, PNG, WebP, CR3): the GPS IFD with its values and the
  tag pointing at it, GeoTIFF tags, and the place names Nikon and Panasonic keep in MakerNotes;
* XMP: every property about coordinates, altitude or a place, whatever its prefix;
* IPTC: the location datasets;
* embedded previews and pictures after the main one: the same, recursively. Data after the end of
  a JPEG that is neither a picture nor a video is blanked;
* MP4/MOV: location atoms and keys, vendor data in ``udta`` and ``uuid`` boxes, and every track
  that is not picture, sound or timecode (GoPro, DJI, Sony, Android and Apple record GPS in one):
  its samples are blanked and its ``trak`` becomes a ``free`` box.

* Matroska and WebM: tags and attachments become ``Void`` elements.

A file that cannot be cleaned with certainty raises ``Unsafe``: a format with no patcher here
(AVI, MPEG-TS, CRW, MRW, X3F), a malformed structure, or a limit passed. The caller then
does not serve it as clean. The rule throughout: known-harmless parts are kept, unknown vendor
parts are blanked, and a structure that cannot be read makes the file unsafe.
"""

import re
import struct
import zlib
from bisect import bisect_right
from collections.abc import AsyncIterator, Callable, Iterable
from dataclasses import dataclass
from typing import NoReturn

from openphotos.media import bmff
from openphotos.media.rawscan import Source, sniff_raw

# Raise it when a file could come out differently: stored plans are then made again.
SCRUB_VERSION = 1

MAX_PATCHES = 200_000
MAX_LITERAL = 16 * 1024 * 1024
MAX_BLOCK = 32 * 1024 * 1024  # largest metadata block read into memory (a moov, an XMP packet)
MAX_IFDS = 64
MAX_ENTRIES = 1024
MAX_DEPTH = 5
MAX_BOXES = 20_000
MAX_CHUNKS = 2_000_000  # PNG chunks
SCAN_BLOCK = 4 * 1024 * 1024


class Unsafe(Exception):  # noqa: N818
    """The location cannot be taken out of this file with certainty. ``str()`` is a short reason
    for logs; it says nothing about the content."""


def _refuse(reason: str) -> NoReturn:
    raise Unsafe(reason)


# --- Patches ----------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Patch:
    offset: int
    length: int
    data: bytes  # ``length`` bytes, or one byte repeated ``length`` times

    @property
    def end(self) -> int:
        return self.offset + self.length

    def part(self, start: int, stop: int) -> bytes:
        """The replacement for file positions ``start`` to ``stop`` (inside the patch)."""
        if len(self.data) == self.length:
            return self.data[start - self.offset : stop - self.offset]
        return self.data * (stop - start)

    def cut(self, start: int, stop: int) -> "Patch":
        data = self.data if len(self.data) != self.length else self.part(start, stop)
        return Patch(start, stop - start, data)


class Patches:
    """Non-overlapping patches in file order; a later one replaces what it covers."""

    def __init__(self) -> None:
        self.items: list[Patch] = []
        self._literal = 0

    def add(self, patch: Patch) -> None:
        if patch.length <= 0:
            return
        if len(patch.data) > 1:
            self._literal += len(patch.data)
        if len(self.items) >= MAX_PATCHES or self._literal > MAX_LITERAL:
            _refuse("too much to patch")
        i = bisect_right(self.items, patch.offset, key=lambda p: p.offset)
        if i > 0 and self.items[i - 1].end > patch.offset:
            i -= 1
        j = i
        kept: list[Patch] = []
        while j < len(self.items) and self.items[j].offset < patch.end:
            old = self.items[j]
            if old.offset < patch.offset:
                kept.append(old.cut(old.offset, patch.offset))
            if old.end > patch.end:
                kept.append(old.cut(patch.end, old.end))
            j += 1
        kept.append(patch)
        self.items[i:j] = sorted(kept, key=lambda p: p.offset)

    def over(self, data: bytes, offset: int) -> bytes:
        """``data`` (read at ``offset``) with the patches applied."""
        return patch_bytes(data, offset, self.items)


def patch_bytes(data: bytes, offset: int, patches: list[Patch]) -> bytes:
    end = offset + len(data)
    i = bisect_right(patches, offset, key=lambda p: p.offset)
    if i > 0 and patches[i - 1].end > offset:
        i -= 1
    if i >= len(patches) or patches[i].offset >= end:
        return data
    out = bytearray(data)
    while i < len(patches) and patches[i].offset < end:
        start, stop = max(patches[i].offset, offset), min(patches[i].end, end)
        out[start - offset : stop - offset] = patches[i].part(start, stop)
        i += 1
    return bytes(out)


async def apply(
    stream: AsyncIterator[bytes], patches: list[Patch], offset: int = 0
) -> AsyncIterator[bytes]:
    """The stream (which starts at ``offset`` of the file) with the patches applied. Holds one
    chunk at a time."""
    pos = offset
    try:
        async for chunk in stream:
            yield patch_bytes(chunk, pos, patches)
            pos += len(chunk)
    finally:
        close = getattr(stream, "aclose", None)
        if close is not None:
            await close()


_HEAD = struct.Struct(">QQB")


def encode(patches: Iterable[Patch]) -> bytes:
    """Patches as stored in ``asset_location_plans.patches``."""
    out = bytearray()
    for p in patches:
        fill = len(p.data) != p.length or p.length == 1
        out += _HEAD.pack(p.offset, p.length, 0 if fill else 1)
        out += p.data[:1] if fill else p.data
    return zlib.compress(bytes(out), 6)


def decode(blob: bytes) -> list[Patch]:
    raw = zlib.decompress(blob)
    out: list[Patch] = []
    pos = 0
    while pos < len(raw):
        offset, length, literal = _HEAD.unpack_from(raw, pos)
        pos += _HEAD.size
        n = length if literal else 1
        if len(raw) - pos < n:
            raise ValueError("a stored location plan is damaged")
        out.append(Patch(offset, length, raw[pos : pos + n]))
        pos += n
    return out


# --- Areas ------------------------------------------------------------------------------------


class Area:
    """A part of the file (possibly in several pieces, like extended XMP or a HEIF item) seen as
    one run of bytes from 0. Reads and patches are mapped to file positions."""

    def __init__(self, src: Source, patches: Patches, spans: list[tuple[int, int]]) -> None:
        self.src, self.patches, self.spans = src, patches, spans
        self.size = sum(n for _, n in spans)

    def _map(self, offset: int, length: int) -> list[tuple[int, int]]:
        out: list[tuple[int, int]] = []
        at = 0
        for start, n in self.spans:
            lo, hi = max(offset, at), min(offset + length, at + n)
            if lo < hi:
                out.append((start + lo - at, hi - lo))
            at += n
        return out

    def read(self, offset: int, length: int) -> bytes:
        """The original bytes, clamped to the area."""
        if offset < 0 or length <= 0:
            return b""
        return b"".join(self.src.read(o, n) for o, n in self._map(offset, length))

    def need(self, offset: int, length: int) -> bytes:
        data = self.read(offset, length)
        if len(data) != length:
            _refuse("truncated structure")
        return data

    def patched(self, offset: int, length: int) -> bytes:
        return b"".join(
            self.patches.over(self.src.read(o, n), o) for o, n in self._map(offset, length)
        )

    def fill(self, offset: int, length: int, byte: bytes = b"\x00") -> None:
        if offset < 0:
            _refuse("bad offset")
        for o, n in self._map(offset, length):
            self.patches.add(Patch(o, n, byte))

    def put(self, offset: int, data: bytes) -> None:
        done = 0
        for o, n in self._map(offset, len(data)):
            self.patches.add(Patch(o, n, data[done : done + n]))
            done += n

    def window(self, offset: int, length: int) -> "Area":
        if offset < 0 or length < 0:
            _refuse("bad offset")
        return Area(self.src, self.patches, self._map(offset, length))


# --- XMP --------------------------------------------------------------------------------------

_PLACE = (
    rb"(?:[\w.-]{0,64}(?:gps|latitude|longitude|longtitude|altitude|geolocation|geotag|geocod)[\w.-]{0,64}"
    rb"|location(?:shown|created|name|id|details)?|sublocation|city|state|provincestate"
    rb"|country(?:name|code)?|worldregion)"
)
_XMP_ATTR = re.compile(rb"(?<![\w.:-])[A-Za-z_][\w.-]*:" + _PLACE + rb"\s*=\s*", re.IGNORECASE)
_XMP_OPEN = re.compile(rb"<([A-Za-z_][\w.-]*:" + _PLACE + rb")(?=[\s/>])", re.IGNORECASE)
# Anything that would give a position away in text we do not parse.
_HINT = re.compile(rb"gps|latitude|longitude|location|geotag|[+-]\d{1,2}\.\d{3,}[+-]\d", re.I)


def _xmp(a: Area) -> None:
    if a.size > MAX_BLOCK:
        _refuse("xmp too large")
    text = bytearray(a.read(0, a.size))
    if b"\x00" in text.rstrip(b"\x00"):
        _refuse("xmp in an unknown encoding")
    if b"<!entity" in text.lower() or b"<!doctype" in text.lower():
        _refuse("xmp with a doctype")

    def blank(start: int, end: int) -> None:
        a.fill(start, end - start, b" ")
        text[start:end] = b" " * (end - start)

    pos = 0
    while m := _XMP_OPEN.search(text, pos):
        close = text.find(b">", m.end())
        if close < 0:
            _refuse("malformed xmp")
        if text[close - 1 : close] == b"/":
            end = close + 1
        else:
            shut = text.find(b"</" + m.group(1), close)
            end = text.find(b">", shut) + 1 if shut >= 0 else 0
            if end <= 0:
                _refuse("malformed xmp")
        blank(m.start(), end)
        pos = end
    pos = 0
    while m := _XMP_ATTR.search(text, pos):
        quote = text[m.end() : m.end() + 1]
        end = text.find(quote, m.end() + 1) + 1 if quote in (b'"', b"'") else 0
        if end <= 0:
            pos = m.end()  # text that only looks like an attribute
            continue
        blank(m.start(), end)
        pos = end
    if _XMP_OPEN.search(text) or re.search(rb"</[\w.-]+:" + _PLACE + rb"\s*>", text, re.I):
        _refuse("malformed xmp")


# --- IPTC and Photoshop resources ---------------------------------------------------------------

_IIM_PLACES = {26, 27, 90, 92, 95, 100, 101}


def _iim(a: Area) -> None:
    data = a.read(0, min(a.size, MAX_BLOCK))
    pos = 0
    while pos + 5 <= len(data) and data[pos] == 0x1C:
        record, dataset = data[pos + 1], data[pos + 2]
        length = int.from_bytes(data[pos + 3 : pos + 5], "big")
        pos += 5
        if length & 0x8000:  # extended dataset: the length of the length
            n = length & 0x7FFF
            if n > 4:
                break
            length = int.from_bytes(data[pos : pos + n], "big")
            pos += n
        if pos + length > len(data):
            break
        if record == 2 and dataset in _IIM_PLACES:
            a.fill(pos, length, b" ")
        pos += length
    if any(data[pos:]) or a.size > len(data):
        a.fill(pos, a.size - pos)  # not datasets: nothing a reader needs


def _photoshop(a: Area, depth: int) -> None:
    pos = 0
    while pos + 12 <= a.size:
        head = a.read(pos, 7)
        if head[:4] != b"8BIM":
            break
        ident = int.from_bytes(head[4:6], "big")
        pascal = 1 + head[6]
        body = pos + 6 + pascal + pascal % 2
        size = int.from_bytes(a.read(body, 4), "big")
        body += 4
        if body + size > a.size:
            break
        block = a.window(body, size)
        if ident == 0x0404:
            _iim(block)
        elif ident == 0x0424:
            _xmp(block)
        elif ident in (0x0422, 0x0423) and size >= 8:
            _tiff(block, depth + 1)
        pos = body + size + size % 2
    if any(a.read(pos, min(a.size - pos, MAX_BLOCK))):
        a.fill(pos, a.size - pos)


# --- TIFF -------------------------------------------------------------------------------------

_ORDERS = {b"II": "<", b"MM": ">"}
_MAGIC = (42, 0x4F52, 0x5352, 0x55)
_TYPE_SIZE = {
    1: 1, 2: 1, 3: 2, 4: 4, 5: 8, 6: 1, 7: 1, 8: 2, 9: 4, 10: 8, 11: 4, 12: 8, 13: 4,
}  # fmt: skip
_CFA = (32803, 34892)
_GPS = 0x8825
_GEOTIFF = {33550, 33922, 34264, 34735, 34736, 34737}
_PANASONIC_PLACES = {0x67, 0x69, 0x6B, 0x6D, 0x6F, 0x80, 0x83}
_NIKON_LOCATION = {0x39}


@dataclass(frozen=True, slots=True)
class _Entry:
    tag: int
    raw: bytes  # the 12 bytes
    at: int  # offset of the value (inline or not)
    length: int  # of the value; 0 for a type we do not know
    ints: tuple[int, ...]  # SHORT, LONG and IFD values, the first few


class _Dir:
    """One IFD, read strictly: a count or an entry table outside the area is ``Unsafe``."""

    def __init__(self, a: Area, order: str, offset: int, base: int = 0) -> None:
        self.a, self.order, self.offset = a, order, offset
        self.count = struct.unpack(order + "H", a.need(offset, 2))[0]
        if self.count > MAX_ENTRIES:
            _refuse("not an ifd")
        self.table = a.need(offset + 2, 12 * self.count)
        tail = a.read(offset + 2 + 12 * self.count, 4)
        self.tail = tail
        self.next = struct.unpack(order + "I", tail)[0] if len(tail) == 4 else 0
        self.entries = [self._entry(i, base) for i in range(self.count)]

    def _entry(self, i: int, base: int) -> _Entry:
        raw = self.table[12 * i : 12 * i + 12]
        tag, typ, n = struct.unpack_from(self.order + "HHI", raw)
        length = _TYPE_SIZE.get(typ, 0) * n
        at = self.offset + 2 + 12 * i + 8
        if length > 4:
            at = base + struct.unpack_from(self.order + "I", raw, 8)[0]
        ints: tuple[int, ...] = ()
        if typ in (3, 4, 13) and n > 0:
            k = min(n, MAX_IFDS)
            width = 2 if typ == 3 else 4
            blob = self.a.read(at, k * width)
            if len(blob) == k * width:
                ints = struct.unpack(f"{self.order}{k}{'H' if typ == 3 else 'I'}", blob)
        return _Entry(tag, raw, at, length, ints)

    def get(self, tag: int) -> _Entry | None:
        return next((e for e in self.entries if e.tag == tag), None)

    def first(self, tag: int) -> int:
        e = self.get(tag)
        return e.ints[0] if e and e.ints else 0

    def erase(self) -> None:
        """Zero the whole IFD and its values."""
        for e in self.entries:
            if e.length > 4 and e.at < self.a.size:
                self.a.fill(e.at, e.length)
        self.a.fill(self.offset, 2 + len(self.table) + len(self.tail))

    def drop(self, tags: set[int]) -> None:
        """Take entries out: the table is written again in the same place, the ones after move
        up, and the freed bytes become zero padding after the next-IFD pointer."""
        keep = [e for e in self.entries if e.tag not in tags]
        if len(keep) == len(self.entries):
            return
        for e in self.entries:
            if e.tag in tags and e.length > 4 and e.at < self.a.size:
                self.a.fill(e.at, e.length)
        block = struct.pack(self.order + "H", len(keep)) + b"".join(e.raw for e in keep) + self.tail
        self.a.put(self.offset, block.ljust(2 + len(self.table) + len(self.tail), b"\x00"))


def _gps_dir(a: Area, order: str, offset: int) -> None:
    if not 0 < offset < a.size - 1:
        return  # points nowhere: there is nothing to erase
    ifd = _Dir(a, order, offset)
    if ifd.count > 64 or any(e.tag > 0xFF for e in ifd.entries):
        _refuse("not a gps ifd")
    ifd.erase()


def _maker_note(a: Area, order: str, e: _Entry) -> None:
    """The two makers that write place names there in clear. Best effort: an unknown MakerNote
    is left alone (server/README.md, "Location in shared albums", lists the limits)."""
    head = a.read(e.at, 18)
    try:
        if head.startswith(b"Panasonic\x00"):
            for tag in _Dir(a, order, e.at + 12).entries:
                if tag.tag in _PANASONIC_PLACES and tag.at < a.size:
                    a.fill(tag.at, tag.length)
        elif head.startswith(b"Nikon\x00\x02") and head[10:12] in _ORDERS:
            inner = a.window(e.at + 10, max(e.length - 10, 0))
            own = _ORDERS[head[10:12]]
            for tag in _Dir(inner, own, struct.unpack(own + "I", head[14:18])[0]).entries:
                if tag.tag in _NIKON_LOCATION and tag.at < inner.size:
                    inner.fill(tag.at, tag.length)
    except (Unsafe, struct.error):
        return


def _tiff(a: Area, depth: int = 0, *, gps_root: bool = False) -> None:
    """A TIFF structure. ``gps_root``: its first IFD is the GPS IFD (Canon CR3's CMT4)."""
    if depth > MAX_DEPTH:
        _refuse("nested too deep")
    head = a.need(0, 8)
    order = _ORDERS.get(head[:2])
    if order is None or struct.unpack_from(order + "H", head, 2)[0] not in _MAGIC:
        _refuse("not a tiff structure")
    first = struct.unpack_from(order + "I", head, 4)[0]
    if gps_root:
        _gps_dir(a, order, first)
        return
    queue = [first]
    seen: set[int] = set()
    while queue:
        offset = queue.pop(0)
        if offset in seen or not 0 < offset < a.size - 1:
            continue
        if len(seen) >= MAX_IFDS:
            _refuse("too many ifds")
        seen.add(offset)
        ifd = _Dir(a, order, offset)
        for e in ifd.entries:
            inside = a.window(e.at, e.length) if e.length else None
            if e.tag == _GPS:
                if not e.ints:
                    _refuse("a gps pointer of an unknown type")
                for target in e.ints:
                    _gps_dir(a, order, target)
            elif e.tag in (0x8769, 0xA005, 0x014A):
                if e.length > 4 * MAX_IFDS:
                    _refuse("too many ifds")
                queue.extend(e.ints)
            elif e.tag == 0x927C:
                _maker_note(a, order, e)
            elif e.tag == 0xC68C:
                _refuse("holds the original raw file, compressed")
            elif inside is None:
                continue
            elif e.tag == 0x02BC:
                _xmp(inside)
            elif e.tag == 0x83BB:
                _iim(inside)
            elif e.tag == 0x8649:
                _photoshop(inside, depth)
            elif e.tag == 0x002E and e.length > 4:  # Panasonic JpgFromRaw
                _embedded_jpeg(inside, depth)
        photometric, compression = ifd.first(0x0106), ifd.first(0x0103)
        if ifd.get(0x0201) and ifd.get(0x0202):
            _embedded_jpeg(a.window(ifd.first(0x0201), ifd.first(0x0202)), depth)
        elif compression in (6, 7) and photometric not in _CFA:
            offsets, counts = ifd.get(0x0111), ifd.get(0x0117)
            if offsets and counts and len(offsets.ints) == 1 and counts.ints:
                _embedded_jpeg(a.window(offsets.ints[0], counts.ints[0]), depth)
        ifd.drop({_GPS} | _GEOTIFF)
        queue.append(ifd.next)


def _embedded_jpeg(a: Area, depth: int) -> None:
    if a.read(0, 3) == b"\xff\xd8\xff":
        _jpeg(a, depth + 1)


# --- JPEG -------------------------------------------------------------------------------------

_EXIF = b"Exif\x00"
_XMP_NS = b"http://ns.adobe.com/xap/1.0/\x00"
_XMP_EXT = b"http://ns.adobe.com/xmp/extension/\x00"
_PS = b"Photoshop 3.0\x00"
_MARKER = re.compile(rb"\xff+[^\x00\xff\xd0-\xd7]")
_TAIL = re.compile(rb"\xff\xd8\xff|ftyp")


def _find(a: Area, pattern: re.Pattern[bytes], start: int, overlap: int) -> tuple[int, bytes]:
    """(offset, match) of the first match at or after ``start``; (-1, b"") without one. Reads
    ``SCAN_BLOCK`` bytes at a time."""
    pos = start
    while pos < a.size:
        block = a.read(pos, SCAN_BLOCK + overlap)
        if not block:
            break
        if m := pattern.search(block):
            return pos + m.start(), m.group()
        pos += max(len(block) - overlap, 1) if pos + len(block) < a.size else len(block)
    return -1, b""


def _jpeg(a: Area, depth: int = 0) -> None:
    """A JPEG and everything after it in the area."""
    if depth > MAX_DEPTH:
        _refuse("nested too deep")
    end = _jpeg_picture(a, depth)
    _after_picture(a, end, depth)


def _jpeg_picture(a: Area, depth: int) -> int:
    """Patches one JPEG at the start of ``a``; returns the offset after its end marker."""
    if a.read(0, 3) != b"\xff\xd8\xff":
        _refuse("not a jpeg")
    pos, scans = 2, 0
    extended: list[tuple[int, int]] = []
    resources: list[tuple[int, int]] = []
    while True:
        head = a.read(pos, 4)
        if len(head) < 2:
            if not scans:
                _refuse("jpeg without a picture")
            break  # cut short: the picture ends with the file
        if head[0] != 0xFF:
            _refuse("malformed jpeg")
        marker = head[1]
        if marker == 0xFF:
            pos += 1
            continue
        if marker == 0xD9:
            pos += 2
            break
        if marker == 0x01 or 0xD0 <= marker <= 0xD8:
            pos += 2
            continue
        if len(head) < 4:
            _refuse("malformed jpeg")
        size = int.from_bytes(head[2:4], "big")
        if size < 2 or pos + 2 + size > a.size:
            _refuse("malformed jpeg")
        body, length = pos + 4, size - 2
        if 0xE0 <= marker <= 0xEF or marker == 0xFE:
            _segment(a, marker, body, length, depth, extended, resources)
        pos += 2 + size
        if marker == 0xDA:
            scans += 1
            at, _ = _find(a, _MARKER, pos, 1)
            if at < 0:
                pos = a.size
                break
            pos = at
    if extended:
        _xmp(_pieces(a, extended))
    if resources:
        _photoshop(_pieces(a, resources), depth)
    return pos


def _pieces(a: Area, parts: list[tuple[int, int]]) -> Area:
    return Area(a.src, a.patches, [s for o, n in parts for s in a.window(o, n).spans])


def _segment(
    a: Area,
    marker: int,
    body: int,
    length: int,
    depth: int,
    extended: list[tuple[int, int]],
    resources: list[tuple[int, int]],
) -> None:
    head = a.read(body, min(length, 40))
    if marker == 0xE1 and head.startswith(_EXIF):
        if length >= 14:
            _tiff(a.window(body + 6, length - 6), depth + 1)
    elif marker == 0xE1 and head.startswith(_XMP_NS):
        _xmp(a.window(body + len(_XMP_NS), length - len(_XMP_NS)))
    elif marker == 0xE1 and head.startswith(_XMP_EXT):
        skip = len(_XMP_EXT) + 40  # the GUID, the full length and this piece's offset
        if length > skip:
            extended.append((body + skip, length - skip))
    elif marker == 0xED and head.startswith(_PS):
        resources.append((body + len(_PS), length - len(_PS)))
    elif marker in (0xE0, 0xEE) or head.startswith((b"ICC_PROFILE\x00", b"MPF\x00")):
        return  # JFIF, Adobe, the colour profile, the index of the pictures after this one
    elif marker == 0xEB or _HINT.search(a.read(body, length)):
        a.fill(body, length)  # C2PA (it may state a position), or vendor data that names one


def _after_picture(a: Area, pos: int, depth: int) -> None:
    """MPF pictures, gain maps and motion-photo videos are cleaned; anything else is blanked."""
    while pos < a.size:
        at, found = _find(a, _TAIL, pos, 8)
        if at < 0:
            a.fill(pos, a.size - pos)
            return
        start = at if found != b"ftyp" else at - 4
        if start < pos:
            a.fill(pos, at + 4 - pos)
            pos = at + 4
            continue
        saved = list(a.patches.items)
        rest = a.window(start, a.size - start)
        try:
            if depth >= MAX_DEPTH:
                _refuse("nested too deep")
            used = _bmff(rest, depth + 1) if found == b"ftyp" else _jpeg_picture(rest, depth + 1)
        except (Unsafe, struct.error, IndexError):
            a.patches.items = saved
            a.fill(pos, at + len(found) - pos)
            pos = at + len(found)
            continue
        a.fill(pos, start - pos)
        pos = start + used


# --- PNG, WebP, GIF -----------------------------------------------------------------------------

_PNG_KEEP = {
    b"IHDR", b"PLTE", b"IDAT", b"IEND", b"tRNS", b"cHRM", b"gAMA", b"iCCP", b"sBIT", b"sRGB",
    b"cICP", b"mDCV", b"cLLI", b"bKGD", b"hIST", b"pHYs", b"sPLT", b"tIME", b"acTL", b"fcTL",
    b"fdAT", b"gdAT", b"gmAP", b"oFFs", b"sTER",
}  # fmt: skip


def _png(a: Area) -> None:
    pos = 8
    for _ in range(MAX_CHUNKS):
        length, kind = struct.unpack(">I4s", a.need(pos, 8))
        body, end = pos + 8, pos + 12 + length
        if end > a.size:
            _refuse("truncated png")
        if kind not in _PNG_KEEP:
            if length > MAX_BLOCK:
                _refuse("png chunk too large")
            if not kind[0] & 0x20:
                _refuse("unknown critical png chunk")
            _png_extra(a, kind, pos, body, length)
            sealed = a.patched(pos + 4, 4 + length)
            if sealed != a.read(pos + 4, 4 + length):
                a.put(body + length, struct.pack(">I", zlib.crc32(sealed)))
        pos = end
        if kind == b"IEND":
            a.fill(pos, a.size - pos)
            return
    _refuse("too many png chunks")


def _png_extra(a: Area, kind: bytes, pos: int, body: int, length: int) -> None:
    if kind == b"eXIf":
        _tiff(a.window(body, length))
        return
    if kind in (b"tEXt", b"zTXt", b"iTXt"):
        data = a.read(body, length)
        key, _, rest = data.partition(b"\x00")
        if kind == b"iTXt" and key == b"XML:com.adobe.xmp" and rest[:1] == b"\x00":
            text = rest[2:].split(b"\x00", 2)
            if len(text) == 3:
                _xmp(a.window(body + length - len(text[2]), len(text[2])))
                return
        elif kind == b"tEXt" and not key.startswith(b"Raw profile") and not _HINT.search(data):
            return
    # EXIF or XMP in hex or compressed, compressed text and vendor chunks: an empty private one.
    a.put(pos + 4, b"paDd")
    a.fill(body, length)


def _webp(a: Area) -> None:
    end = 8 + struct.unpack("<I", a.need(4, 4))[0]
    if end > a.size:
        _refuse("truncated webp")
    pos = 12
    for _ in range(MAX_BOXES):
        if pos + 8 > end:
            a.fill(pos, a.size - pos)
            return
        kind, length = struct.unpack("<4sI", a.need(pos, 8))
        if pos + 8 + length > a.size:
            _refuse("truncated webp")
        block = a.window(pos + 8, length)
        if kind == b"EXIF" and length >= 8:
            _tiff(block.window(6, length - 6) if block.read(0, 5) == _EXIF else block)
        elif kind == b"XMP ":
            _xmp(block)
        elif kind not in (b"VP8 ", b"VP8L", b"VP8X", b"ALPH", b"ANIM", b"ANMF", b"ICCP"):
            block.fill(0, length)
        pos += 8 + length + length % 2
    _refuse("too many webp chunks")


def _gif(a: Area) -> None:
    flags = a.need(10, 1)[0]
    pos = 13 + (3 << ((flags & 7) + 1) if flags & 0x80 else 0)

    def blocks(at: int) -> int:
        while n := a.need(at, 1)[0]:
            at += 1 + n
        return at + 1

    for _ in range(MAX_CHUNKS):
        kind = a.need(pos, 1)[0]
        if kind == 0x3B:
            a.fill(pos + 1, a.size - pos - 1)
            return
        if kind == 0x2C:
            local = a.need(pos + 9, 1)[0]
            pos = blocks(pos + 11 + (3 << ((local & 7) + 1) if local & 0x80 else 0))
        elif kind == 0x21:
            label, start = a.need(pos + 1, 1)[0], pos + 2
            app = a.read(start, 12) if label == 0xFF else b""
            if app[1:] == b"XMP DataXMP":  # the packet lies there raw, then a trailer
                at, _ = _find(a, re.compile(rb"\x01\xff\xfe\xfd"), start + 12, 3)
                if at < 0:
                    _refuse("malformed gif")
                _xmp(a.window(start + 12, at - start - 12))
                pos = blocks(at + 257)
                continue
            pos = blocks(start)
            if label in (0xFE, 0x01) or (
                label == 0xFF and app[1:9] not in (b"NETSCAPE", b"ANIMEXTS")
            ):
                _gif_text(a, start, pos)
        else:
            _refuse("malformed gif")
    _refuse("too many gif blocks")


def _gif_text(a: Area, start: int, end: int) -> None:
    """Comments and unknown extensions: their bytes are blanked when they hint at a place."""
    if end - start > MAX_BLOCK:
        _refuse("gif extension too large")
    data = a.read(start, end - start)
    parts: list[tuple[int, int]] = []
    pos = 0
    while pos < len(data) and data[pos]:
        parts.append((pos + 1, data[pos]))
        pos += 1 + data[pos]
    if _HINT.search(b"".join(data[o : o + n] for o, n in parts)):
        for o, n in parts:
            a.fill(start + o, n, b" ")


# --- ISO base media (MP4, MOV, 3GP, HEIF, AVIF, CR3) ----------------------------------------------

_XMP_UUID = bytes.fromhex("be7acfcb97a942e89c71999491e3afac")
_PRVW_UUID = bytes.fromhex("eaf42b5e1c984b88b9fbb7dc406e4d16")
_TOP_KEEP = {b"ftyp", b"styp", b"mdat", b"moof", b"mfra", b"sidx", b"ssix", b"prft", b"pdin"}
_MOOV_KEEP = {b"mvhd", b"mvex", b"iods", b"pssh"}
_TRAK_KEEP = {b"tkhd", b"mdia", b"edts", b"tref", b"tapt", b"load", b"clip", b"matt", b"trgr"}
_UDTA_KEEP = {
    b"\xa9mak", b"\xa9mod", b"\xa9swr", b"\xa9day", b"\xa9too", b"\xa9nam", b"\xa9ART",
    b"\xa9alb", b"\xa9gen", b"name", b"titl", b"cprt", b"auth", b"hnti", b"hinf",
}  # fmt: skip
_PICTURE_AND_SOUND = {b"vide", b"soun", b"tmcd", b"auxv", b"pict"}
_PLACE_KEY = re.compile(rb"location|gps|geo|latitude|longitude|altitude", re.I)
# An EXIF GPS pointer, little and big endian: what a Canon CTMD record would hold.
_GPS_ENTRY = re.compile(rb"\x25\x88\x04\x00\x01\x00\x00\x00|\x88\x25\x00\x04\x00\x00\x00\x01")


@dataclass(frozen=True, slots=True)
class _Box:
    kind: bytes
    start: int
    body: int
    end: int


def _boxes(a: Area, *, lenient: bool = False) -> tuple[list[_Box], int]:
    """The boxes of an area and where they end. ``lenient``: stop at the first thing that is no
    box (the caller blanks the rest) instead of refusing."""
    out: list[_Box] = []
    pos = 0
    while pos + 8 <= a.size:
        head = a.read(pos, 16)
        size, kind = struct.unpack_from(">I4s", head)
        header = 8
        if size == 1 and len(head) == 16:
            size, header = struct.unpack_from(">Q", head, 8)[0], 16
        elif size == 0:
            if kind == b"\x00\x00\x00\x00":
                break
            size = a.size - pos
        if kind == b"mdat" and size > a.size - pos >= header:
            size = a.size - pos  # an interrupted recording
        if size < header or pos + size > a.size:
            if lenient:
                break
            _refuse("malformed box")
        if len(out) >= MAX_BOXES:
            _refuse("too many boxes")
        out.append(_Box(kind, pos, pos + header, pos + size))
        pos += size
    return out, pos


def _neutral(a: Area, box: _Box) -> None:
    """Turn a box into free space of the same size."""
    a.put(box.start + 4, b"free")
    a.fill(box.body, box.end - box.body)


def _bmff(a: Area, depth: int = 0) -> int:
    """Patches the file and returns where its boxes end."""
    if depth > MAX_DEPTH:
        _refuse("nested too deep")
    boxes, end = _boxes(a, lenient=True)
    if not any(b.kind in (b"moov", b"meta") for b in boxes):
        _refuse("no moov or meta box")
    brand = next((a.read(b.body, 4) for b in boxes if b.kind == b"ftyp"), b"")
    fragmented = any(b.kind == b"moof" for b in boxes)
    for box in boxes:
        inner = a.window(box.body, box.end - box.body)
        if box.kind == b"moov":
            _moov(a, inner, crx=brand == b"crx ", fragmented=fragmented, depth=depth)
        elif box.kind == b"meta":
            _meta(a, box, depth, top=True)
        elif box.kind == b"mpvd":  # Samsung's motion photo: a whole video
            _bmff(inner, depth + 1)
        elif box.kind in (b"free", b"skip", b"wide"):
            inner.fill(0, inner.size)  # some dash cameras keep their GPS log here
        elif box.kind == b"uuid":
            _uuid(a, box, depth)
        elif box.kind not in _TOP_KEEP:
            _neutral(a, box)
    if depth == 0:
        a.fill(end, a.size - end)  # trailers after the last box (Insta360 keeps GPS there)
    return end


def _uuid(a: Area, box: _Box, depth: int) -> None:
    ident = a.read(box.body, 16)
    inner = a.window(box.body + 16, max(box.end - box.body - 16, 0))
    if ident == _XMP_UUID:
        _xmp(inner)
    elif ident == _PRVW_UUID:
        at = inner.read(0, 80).find(b"\xff\xd8\xff")
        if at >= 0:
            _embedded_jpeg(inner.window(at, inner.size - at), depth)
    elif ident == bmff.CANON_UUID:
        for cmt in _boxes(inner)[0]:
            block = inner.window(cmt.body, cmt.end - cmt.body)
            if cmt.kind in (b"CMT1", b"CMT2", b"CMT4") and block.size >= 8:
                _tiff(block, depth + 1, gps_root=cmt.kind == b"CMT4")
    else:
        _neutral(a, box)


def _moov(a: Area, moov: Area, *, crx: bool, fragmented: bool, depth: int) -> None:
    if moov.size > MAX_BLOCK:
        _refuse("moov too large")
    for box in _boxes(moov)[0]:
        inner = moov.window(box.body, box.end - box.body)
        if box.kind == b"trak":
            _trak(a, moov, box, crx=crx, fragmented=fragmented, depth=depth)
        elif box.kind == b"udta":
            _udta(inner, depth)
        elif box.kind == b"meta":
            _meta(moov, box, depth)
        elif box.kind == b"uuid":
            _uuid(moov, box, depth)
        elif box.kind == b"gps ":
            _refuse("a dash camera's gps index")
        elif box.kind not in _MOOV_KEEP:
            _neutral(moov, box)


def _udta(udta: Area, depth: int) -> None:
    boxes, end = _boxes(udta, lenient=True)
    for box in boxes:
        if box.kind == b"meta":
            _meta(udta, box, depth)
        elif box.kind not in _UDTA_KEEP:
            _neutral(udta, box)
    if any(udta.read(end, udta.size - end)):
        udta.fill(end, udta.size - end)


def _child(a: Area, *path: bytes) -> Area | None:
    for kind in path:
        box = next((b for b in _boxes(a, lenient=True)[0] if b.kind == kind), None)
        if box is None:
            return None
        a = a.window(box.body, box.end - box.body)
    return a


def _trak(
    a: Area, moov: Area, box: _Box, *, crx: bool, fragmented: bool, depth: int
) -> None:  # fmt: skip
    trak = moov.window(box.body, box.end - box.body)
    hdlr = _child(trak, b"mdia", b"hdlr")
    handler = hdlr.read(8, 4) if hdlr else b""
    stbl = _child(trak, b"mdia", b"minf", b"stbl")
    if handler in _PICTURE_AND_SOUND:
        for child in _boxes(trak)[0]:
            if child.kind == b"udta":
                _udta(trak.window(child.body, child.end - child.body), depth)
            elif child.kind == b"meta":
                _meta(trak, child, depth)
            elif child.kind not in _TRAK_KEEP:
                _neutral(trak, child)
        if crx and stbl is not None:  # the full-size JPEG preview is a track of its own
            for offset, length in _samples(stbl)[:1]:
                _embedded_jpeg(a.window(offset, length), depth)
        return
    if stbl is None:
        _refuse("a data track without a sample table")
    if fragmented:
        _refuse("a data track in a fragmented video")
    runs = _samples(stbl)
    if crx:  # CTMD: exposure and white balance a RAW developer needs; Canon's GPS is in CMT4
        for offset, length in runs:
            if length > MAX_BLOCK or _GPS_ENTRY.search(a.read(offset, length)):
                _refuse("gps in canon timed metadata")
        return
    for offset, length in runs:
        a.fill(offset, length)
    _neutral(moov, box)


def _samples(stbl: Area) -> list[tuple[int, int]]:
    """The (offset, length) runs of a track's samples, one per chunk."""
    tables = {b.kind: stbl.window(b.body, b.end - b.body) for b in _boxes(stbl)[0]}
    sizes, runs_of = tables.get(b"stsz"), tables.get(b"stsc")
    wide = b"co64" in tables
    chunks = tables.get(b"co64") or tables.get(b"stco")
    if sizes is None or runs_of is None or chunks is None:
        _refuse("incomplete sample table")
    fixed, count = struct.unpack(">II", sizes.need(4, 8))
    n = struct.unpack(">I", chunks.need(4, 4))[0]
    if n > MAX_PATCHES or count > 20 * MAX_PATCHES:
        _refuse("too many samples")
    offsets = struct.unpack(f">{n}{'Q' if wide else 'I'}", chunks.need(8, n * (8 if wide else 4)))
    each = () if fixed else struct.unpack(f">{count}I", sizes.need(12, 4 * count))
    m = struct.unpack(">I", runs_of.need(4, 4))[0]
    if m > MAX_PATCHES:
        _refuse("too many samples")
    table = list(struct.iter_unpack(">III", runs_of.need(8, 12 * m)))
    out: list[tuple[int, int]] = []
    sample = row = 0
    for i, offset in enumerate(offsets, start=1):
        while row + 1 < len(table) and table[row + 1][0] <= i:
            row += 1
        if not table or table[row][0] > i:
            _refuse("malformed sample table")
        per = min(table[row][1], count - sample)
        length = fixed * per if fixed else sum(each[sample : sample + per])
        sample += per
        if length:
            out.append((offset, length))
    if sample != count:
        _refuse("malformed sample table")
    return out


def _meta(parent: Area, box: _Box, depth: int, *, top: bool = False) -> None:
    """A ``meta`` box: HEIF items (at the ``top`` of a file, where ``parent`` is that file),
    QuickTime keys (``mdta``) or iTunes tags (``mdir``). Any other kind is blanked."""
    if box.end - box.start > MAX_BLOCK:
        _refuse("meta too large")
    body = parent.window(box.body, box.end - box.body)
    if body.read(4, 4) != b"hdlr":  # QuickTime leaves the version and flags out
        body = body.window(4, max(body.size - 4, 0))
    boxes, _ = _boxes(body)
    parts = {b.kind: body.window(b.body, b.end - b.body) for b in boxes}
    hdlr = parts.get(b"hdlr")
    handler = hdlr.read(8, 4) if hdlr else b""
    ilst = parts.get(b"ilst")
    if handler == b"pict" and top:
        _heif(parent, parts, depth)
    elif handler == b"mdta" and b"keys" in parts:
        if ilst is not None:
            _mdta(parts[b"keys"], ilst)
    elif handler == b"mdir":
        for item in _boxes(ilst)[0] if ilst else []:
            if item.kind not in _UDTA_KEEP and ilst:
                _neutral(ilst, item)
    else:
        _neutral(parent, box)


def _mdta(keys: Area, ilst: Area) -> None:
    listed = keys.window(8, keys.size - 8)
    names = [listed.read(b.body, b.end - b.body) for b in _boxes(listed)[0]]
    for item in _boxes(ilst)[0]:
        index = struct.unpack(">I", item.kind)[0]
        if 1 <= index <= len(names) and not _PLACE_KEY.search(names[index - 1]):
            continue
        inner = ilst.window(item.body, item.end - item.body)
        for leaf in _boxes(inner)[0]:
            if leaf.kind == b"data" and leaf.end - leaf.body >= 8:
                inner.fill(leaf.body + 8, leaf.end - leaf.body - 8, b" ")
            else:
                _neutral(inner, leaf)


def _heif(file: Area, parts: dict[bytes, Area], depth: int) -> None:
    iinf, iloc = parts.get(b"iinf"), parts.get(b"iloc")
    if iinf is None or iloc is None:
        _refuse("heif without items")
    info = iinf.read(0, iinf.size)
    items = bmff._iinf(info, bmff.Box(b"iinf", 0, 0, len(info)))  # noqa: SLF001
    declared = int.from_bytes(info[4:6] if info[:1] == b"\x00" else info[4:8], "big")
    if len(items) != declared:
        _refuse("heif items of an old version")
    where = iloc.read(0, iloc.size)
    bmff._iloc(where, bmff.Box(b"iloc", 0, 0, len(where)), items)  # noqa: SLF001
    idat = parts.get(b"idat")
    for item in items.values():
        mime = item.mime.lower()
        is_xmp = item.kind == b"mime" and ("xmp" in mime or "rdf" in mime)
        if not (is_xmp or item.kind in (b"Exif", b"jpeg") or mime == "image/jpeg"):
            continue
        base = {0: file, 1: idat}.get(item.method)
        if base is None or not item.extents or len(item.extents) >= 64:
            _refuse("heif item stored in an unknown way")
        extents = [(item.base + o, n) for o, n in item.extents]
        if any(n == 0 or o + n > base.size for o, n in extents):
            _refuse("heif item outside the file")
        block = _pieces(base, extents)
        if is_xmp:
            _xmp(block)
        elif item.kind == b"Exif":
            skip = 4 + struct.unpack(">I", block.need(0, 4))[0]
            if skip + 8 <= block.size:
                _tiff(block.window(skip, block.size - skip), depth + 1)
        else:
            _embedded_jpeg(block, depth)


# --- Matroska and WebM ----------------------------------------------------------------------------

_EBML, _SEGMENT, _CLUSTER, _TRACKS = 0x1A45DFA3, 0x18538067, 0x1F43B675, 0x1654AE6B
_MKV_KEEP = {0x114D9B74, 0x1549A966, _TRACKS, 0x1C53BB6B, 0xEC, 0xBF}  # seek, info, cues, void, crc
_MKV_DROP = {0x1254C367, 0x1941A469, 0x1043A770}  # tags, attachments, chapters
_IN_CLUSTER = {0xE7, 0xA3, 0xA0, 0xAB, 0xA7, 0x5854, 0xAF, 0xEC, 0xBF}


def _element(a: Area, pos: int) -> tuple[int, int, int | None]:
    """(id, offset of the body, its size or None when it is unknown) of an EBML element."""
    head = a.read(pos, 12)
    n = 9 - head[0].bit_length() if head and head[0] else 9
    if n > 4 or len(head) <= n or not head[n]:
        _refuse("malformed matroska")
    width = 9 - head[n].bit_length()
    raw = int.from_bytes(head[n : n + width], "big") & ((1 << 7 * width) - 1)
    if len(head) < n + width:
        _refuse("malformed matroska")
    size = None if raw == (1 << 7 * width) - 1 else raw
    return int.from_bytes(head[:n], "big"), pos + n + width, size


def _matroska(a: Area) -> None:
    ident, body, size = _element(a, 0)
    if ident != _EBML or size is None:
        _refuse("malformed matroska")
    ident, pos, size = _element(a, body + size)
    end = a.size if size is None else pos + size
    if ident != _SEGMENT:
        _refuse("malformed matroska")
    end = min(end, a.size)  # an interrupted recording
    open_cluster = tracks = False
    for _ in range(MAX_CHUNKS):
        if pos >= end:
            break
        ident, body, size = _element(a, pos)
        if open_cluster and ident in _IN_CLUSTER and size is not None:
            pos = body + size
            continue
        open_cluster = False
        if ident == _CLUSTER:
            open_cluster = size is None
            pos = body if size is None else body + size
            continue
        if size is None or body + size > a.size:
            _refuse("malformed matroska")
        stop = body + size
        if ident in _MKV_DROP:
            total = stop - pos  # a Void element of the same length
            a.put(
                pos,
                b"\xec"
                + (
                    (total - 9 | 1 << 56).to_bytes(8, "big")
                    if total >= 9
                    else bytes([0x80 | total - 2])
                ),
            )
            head = 9 if total >= 9 else 2
            a.fill(pos + head, total - head)
        elif ident not in _MKV_KEEP:
            _refuse("unknown matroska element")
        elif ident == _TRACKS:
            tracks = True
            _mkv_tracks(a.window(body, size))
        pos = stop
    else:
        _refuse("too many matroska elements")
    if not tracks:
        _refuse("matroska without tracks")
    a.fill(end, a.size - end)


def _mkv_tracks(a: Area) -> None:
    """Picture and sound only: a subtitle or metadata track could hold a GPS log."""
    pos = 0
    while pos < a.size:
        ident, body, size = _element(a, pos)
        if size is None:
            _refuse("malformed matroska")
        pos, inner = body + size, body
        while ident == 0xAE and inner < pos:
            field, value, n = _element(a, inner)
            if n is None:
                _refuse("malformed matroska")
            if field == 0x83 and int.from_bytes(a.read(value, n), "big") not in (1, 2):
                _refuse("a matroska track that is not picture or sound")
            inner = value + n


# --- Fuji RAF -----------------------------------------------------------------------------------


def _raf(a: Area) -> None:
    offset, length = struct.unpack(">II", a.need(84, 8))
    if a.read(offset, 3) != b"\xff\xd8\xff" or offset + length > a.size:
        _refuse("raf without its jpeg")
    _jpeg(a.window(offset, length), 1)


# --- Entry point ----------------------------------------------------------------------------------


class _Budget:
    """A ``Source`` that stops a hostile file from being read over and over."""

    def __init__(self, src: Source) -> None:
        self.src, self.size = src, src.size
        self.left = 6 * src.size + 64 * 1024 * 1024
        self.calls = 5_000_000

    def read(self, offset: int, length: int) -> bytes:
        data = self.src.read(offset, length)
        self.left -= len(data)
        self.calls -= 1
        if self.left < 0 or self.calls < 0:
            _refuse("too much work")
        return data


def _patcher(src: Source) -> Callable[[Area], object]:
    head = src.read(0, 16)
    if head[:3] == b"\xff\xd8\xff":
        return _jpeg
    if head[:8] == b"\x89PNG\r\n\x1a\n":
        return _png
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return _webp
    if head[:6] in (b"GIF87a", b"GIF89a"):
        return _gif
    if head[:4] == b"\x1a\x45\xdf\xa3":
        return _matroska
    raw = sniff_raw(head)
    if raw == "tiff":
        return _tiff
    if raw == "raf":
        return _raf
    if raw == "cr3" or head[4:8] in (b"ftyp", b"moov", b"mdat", b"free", b"wide", b"skip"):
        return _bmff
    _refuse("no way to clean this format")


def plan(src: Source) -> list[Patch]:
    """The patches that take the location out of ``src``; ``[]`` when there is nothing to take
    out. Raises ``Unsafe`` when that cannot be done with certainty. Errors of ``src.read``
    propagate."""
    patches = Patches()
    bounded = _Budget(src)
    try:
        _patcher(src)(Area(bounded, patches, [(0, src.size)]))
    except (struct.error, IndexError, OverflowError, RecursionError) as exc:
        raise Unsafe(f"malformed file ({type(exc).__name__})") from None
    # Leave out what changes nothing, so a file without a location needs no patching at all.
    return [p for p in patches.items if not _same(src, p)]


def _same(src: Source, p: Patch) -> bool:
    if p.length > SCAN_BLOCK:
        return False
    return src.read(p.offset, p.length) == p.part(p.offset, p.end)
