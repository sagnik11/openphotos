"""Container readers for still-image formats: JPEG, PNG, WebP, GIF.

Each returns an ``ImageParts``: the embedded EXIF (a TIFF structure), XMP packet and IPTC block,
plus pixel dimensions from the container itself. JPEG and WebP are parsed from a head buffer
(metadata lives at the start); PNG is walked with ranged reads up to the first ``IDAT``.
Everything is bounded and tolerant: truncated or corrupt structures yield what was read so far.
"""

import struct
import zlib
from dataclasses import dataclass

from openphotos.media.bmff import Reader
from openphotos.media.embedded import EXIF_HEADER, MAX_XMP, XMP_NAMESPACE

MAX_SEGMENTS = 256
MAX_PNG_CHUNKS = 64
MAX_CHUNK_READ = 1024 * 1024

_SOF = frozenset({0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF})


@dataclass
class ImageParts:
    exif: bytes | None = None  # a TIFF structure (starts with II or MM)
    xmp: bytes | None = None
    iptc: bytes | None = None  # Photoshop 3.0 APP13 payload
    width: int | None = None
    height: int | None = None
    complete: bool = True  # False when the structure was cut short or invalid


def parse_jpeg(data: bytes) -> ImageParts:
    parts = ImageParts()
    if data[:2] != b"\xff\xd8":
        parts.complete = False
        return parts
    pos, seen = 2, 0
    n = len(data)
    while pos + 4 <= n and seen < MAX_SEGMENTS:
        if data[pos] != 0xFF:
            parts.complete = False
            break
        marker = data[pos + 1]
        if marker == 0xFF:  # fill byte
            pos += 1
            continue
        if marker == 0x00 or marker == 0x01 or 0xD0 <= marker <= 0xD8:
            pos += 2
            continue
        seen += 1
        length = struct.unpack_from(">H", data, pos + 2)[0]
        if length < 2:
            parts.complete = False
            break
        body_start, body_end = pos + 4, pos + 2 + length
        if body_end > n:
            parts.complete = False
            break
        body = data[body_start:body_end]
        if marker == 0xE1:
            if body.startswith(EXIF_HEADER) and parts.exif is None:
                parts.exif = body[6:]
            elif body.startswith(XMP_NAMESPACE) and parts.xmp is None:
                parts.xmp = body[len(XMP_NAMESPACE) : len(XMP_NAMESPACE) + MAX_XMP]
        elif marker == 0xED and parts.iptc is None:
            parts.iptc = body
        elif marker in _SOF and len(body) >= 5 and parts.width is None:
            parts.height, parts.width = struct.unpack_from(">HH", body, 1)
        elif marker == 0xDA:  # start of scan: no more metadata segments
            break
        pos = body_end
    return parts


async def parse_png(read: Reader, size: int) -> ImageParts:
    parts = ImageParts()
    head = await read(0, 8)
    if head != b"\x89PNG\r\n\x1a\n":
        parts.complete = False
        return parts
    pos = 8
    for _ in range(MAX_PNG_CHUNKS):
        if pos + 12 > size:
            break
        header = await read(pos, 8)
        if len(header) < 8:
            parts.complete = False
            break
        length, kind = struct.unpack(">I4s", header)
        if length > 0x7FFFFFFF or pos + 12 + length > size:
            parts.complete = False
            break
        if kind in (b"IDAT", b"IEND"):
            break
        wanted = kind in (b"IHDR", b"eXIf", b"iTXt")
        if wanted and length <= MAX_CHUNK_READ:
            body = await read(pos + 8, length)
            if kind == b"IHDR" and len(body) >= 8:
                parts.width, parts.height = struct.unpack_from(">II", body)
            elif kind == b"eXIf" and parts.exif is None:
                parts.exif = body
            elif kind == b"iTXt" and parts.xmp is None:
                parts.xmp = _png_xmp(body)
        pos += 12 + length
    return parts


def _png_xmp(body: bytes) -> bytes | None:
    keyword, sep, rest = body.partition(b"\x00")
    if not sep or keyword != b"XML:com.adobe.xmp" or len(rest) < 2:
        return None
    compressed, _method = rest[0], rest[1]
    rest = rest[2:]
    for _ in range(2):  # language tag, translated keyword
        _, sep, rest = rest.partition(b"\x00")
        if not sep:
            return None
    if not compressed:
        return rest[:MAX_XMP]
    try:
        out = zlib.decompressobj().decompress(rest, MAX_XMP)  # output capped: no zip bombs
    except zlib.error:
        return None
    return out


def parse_webp(data: bytes) -> ImageParts:
    parts = ImageParts()
    if data[:4] != b"RIFF" or data[8:12] != b"WEBP":
        parts.complete = False
        return parts
    pos, n = 12, len(data)
    for _ in range(MAX_SEGMENTS):
        if pos + 8 > n:
            break
        kind, length = struct.unpack_from("<4sI", data, pos)
        body = data[pos + 8 : pos + 8 + length]
        if len(body) < length and kind not in (b"EXIF", b"XMP "):
            parts.complete = False
            break
        if kind == b"VP8X" and len(body) >= 10:
            parts.width = int.from_bytes(body[4:7], "little") + 1
            parts.height = int.from_bytes(body[7:10], "little") + 1
        elif kind == b"VP8L" and len(body) >= 5 and body[0] == 0x2F and parts.width is None:
            bits = int.from_bytes(body[1:5], "little")
            parts.width, parts.height = (bits & 0x3FFF) + 1, ((bits >> 14) & 0x3FFF) + 1
        elif kind == b"VP8 " and len(body) >= 10 and body[3:6] == b"\x9d\x01\x2a":
            if parts.width is None:
                w, h = struct.unpack_from("<HH", body, 6)
                parts.width, parts.height = w & 0x3FFF, h & 0x3FFF
        elif kind == b"EXIF" and parts.exif is None:
            parts.exif = body[6:] if body.startswith(EXIF_HEADER) else body
        elif kind == b"XMP " and parts.xmp is None:
            parts.xmp = body[:MAX_XMP]
        pos += 8 + length + (length & 1)
    return parts


def parse_gif(data: bytes) -> ImageParts:
    parts = ImageParts()
    if data[:6] not in (b"GIF87a", b"GIF89a") or len(data) < 10:
        parts.complete = False
        return parts
    parts.width, parts.height = struct.unpack_from("<HH", data, 6)
    return parts
