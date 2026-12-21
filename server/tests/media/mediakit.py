"""Builders for the media fixtures. Every fixture is generated here, byte by byte, so there is no
binary test data in the repository and nothing to license: a tiny TIFF/EXIF writer, JPEG, PNG,
WebP and ISO-BMFF (MP4/MOV/HEIC) assemblers.
"""

import struct
import zlib
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

Value = tuple[
    str, Any
]  # ("ascii", "text") | ("short", [..]) | ("long", [..]) | ("rational", [(n, d)])

_TYPE = {"byte": 1, "ascii": 2, "short": 3, "long": 4, "rational": 5, "undef": 7, "srational": 10}
_SIZE = {1: 1, 2: 1, 3: 2, 4: 4, 5: 8, 7: 1, 10: 8}


def _encode(order: str, kind: str, value: Any) -> tuple[int, int, bytes]:
    code = _TYPE[kind]
    if kind == "ascii":
        raw = value.encode() + b"\x00"
        return code, len(raw), raw
    if kind == "undef":
        return code, len(value), value
    items = value if isinstance(value, list) else [value]
    if kind == "byte":
        return code, len(items), bytes(items)
    if kind == "short":
        return code, len(items), b"".join(struct.pack(order + "H", v) for v in items)
    if kind == "long":
        return code, len(items), b"".join(struct.pack(order + "I", v) for v in items)
    return code, len(items), b"".join(struct.pack(order + "II", n, d) for n, d in items)


def _ifd(order: str, entries: dict[int, Value], base: int, pointers: dict[int, int]) -> bytes:
    """One IFD placed at absolute offset ``base``; out-of-line values follow the table."""
    items: list[tuple[int, int, int, bytes]] = []
    for tag, (kind, value) in sorted(entries.items()):
        items.append((tag, *_encode(order, kind, value)))
    for tag, target in pointers.items():
        items.append((tag, 4, 1, struct.pack(order + "I", target)))
    items.sort(key=lambda it: it[0])
    table = struct.pack(order + "H", len(items))
    data_at = base + 2 + 12 * len(items) + 4
    extra = b""
    for tag, typ, count, raw in items:
        if len(raw) <= 4:
            slot = raw.ljust(4, b"\x00")
        else:
            slot = struct.pack(order + "I", data_at + len(extra))
            extra += raw + (b"\x00" if len(raw) % 2 else b"")
        table += struct.pack(order + "HHI", tag, typ, count) + slot
    return table + struct.pack(order + "I", 0) + extra


def tiff(
    ifd0: dict[int, Value],
    exif: dict[int, Value] | None = None,
    gps: dict[int, Value] | None = None,
    order: str = "<",
) -> bytes:
    """A TIFF structure with IFD0 and optional Exif and GPS sub-IFDs."""
    header = (b"II" if order == "<" else b"MM") + struct.pack(order + "HI", 42, 8)
    pointers = {0x8769: 0, 0x8825: 0}
    wanted = {t: p for t, p in pointers.items() if (exif if t == 0x8769 else gps)}
    size0 = len(_ifd(order, ifd0, 8, wanted))
    exif_at = 8 + size0
    exif_blob = _ifd(order, exif, exif_at, {}) if exif else b""
    gps_at = exif_at + len(exif_blob)
    gps_blob = _ifd(order, gps, gps_at, {}) if gps else b""
    real = {t: (exif_at if t == 0x8769 else gps_at) for t in wanted}
    return header + _ifd(order, ifd0, 8, real) + exif_blob + gps_blob


def ascii_(text: str) -> Value:
    return ("ascii", text)


def rat(value: float, den: int = 1000) -> tuple[int, int]:
    return round(value * den), den


def dms(value: float) -> Value:
    value = abs(value)
    deg = int(value)
    minutes = int((value - deg) * 60)
    seconds = (value - deg - minutes / 60) * 3600
    return ("rational", [(deg, 1), (minutes, 1), (round(seconds * 1000), 1000)])


def gps_ifd(
    lat: float,
    lon: float,
    alt: float | None = None,
    utc: datetime | None = None,
    direction: float | None = None,
) -> dict[int, Value]:
    out: dict[int, Value] = {
        0x01: ascii_("N" if lat >= 0 else "S"),
        0x02: dms(lat),
        0x03: ascii_("E" if lon >= 0 else "W"),
        0x04: dms(lon),
    }
    if alt is not None:
        out[0x05] = ("byte", [0 if alt >= 0 else 1])
        out[0x06] = ("rational", [rat(abs(alt), 100)])
    if utc is not None:
        out[0x07] = ("rational", [(utc.hour, 1), (utc.minute, 1), (utc.second, 1)])
        out[0x1D] = ascii_(utc.strftime("%Y:%m:%d"))
    if direction is not None:
        out[0x11] = ("rational", [rat(direction, 100)])
    return out


def full_exif(
    *,
    original: str = "2023:12:24 18:15:00",
    offset: str | None = "+05:30",
    subsec: str | None = "250",
    make: str = "NIKON CORPORATION",
    model: str = "NIKON D850",
    lens: str = "AF-S NIKKOR 24-70mm f/2.8E ED VR",
    gps: dict[int, Value] | None = None,
    orientation: int = 6,
) -> bytes:
    exif: dict[int, Value] = {
        0x829A: ("rational", [(1, 250)]),
        0x829D: ("rational", [(28, 10)]),
        0x8827: ("short", [400]),
        0x9003: ascii_(original),
        0x9004: ascii_(original),
        0x920A: ("rational", [(500, 10)]),
        0xA405: ("short", [50]),
        0xA434: ascii_(lens),
        0xA002: ("long", [6000]),
        0xA003: ("long", [4000]),
        0x927C: ("undef", b"\x01\x02\x03\x04binary maker note"),
        0xA431: ascii_("SERIAL123"),
    }
    if offset is not None:
        exif[0x9011] = ascii_(offset)
    if subsec is not None:
        exif[0x9291] = ascii_(subsec)
    ifd0: dict[int, Value] = {
        0x010F: ascii_(make),
        0x0110: ascii_(model),
        0x0112: ("short", [orientation]),
        0x0131: ascii_("Ver.1.10"),
        0x0132: ascii_(original),
    }
    return tiff(ifd0, exif, gps)


def jpeg(
    exif: bytes | None = None,
    *,
    xmp: str | None = None,
    iptc: bytes | None = None,
    width: int = 64,
    height: int = 48,
    scan: bytes = b"\x00" * 32,
) -> bytes:
    out = b"\xff\xd8"
    if exif is not None:
        body = b"Exif\x00\x00" + exif
        out += b"\xff\xe1" + struct.pack(">H", len(body) + 2) + body
    if xmp is not None:
        body = b"http://ns.adobe.com/xap/1.0/\x00" + xmp.encode()
        out += b"\xff\xe1" + struct.pack(">H", len(body) + 2) + body
    if iptc is not None:
        out += b"\xff\xed" + struct.pack(">H", len(iptc) + 2) + iptc
    sof = struct.pack(">BHHB", 8, height, width, 1) + b"\x01\x11\x00"
    out += b"\xff\xc0" + struct.pack(">H", len(sof) + 2) + sof
    sos = b"\x01\x01\x00\x00\x3f\x00"
    out += b"\xff\xda" + struct.pack(">H", len(sos) + 2) + sos + scan + b"\xff\xd9"
    return out


def iptc_block(date: str, time: str, keywords: tuple[str, ...] = ()) -> bytes:
    def record(dataset: int, value: str) -> bytes:
        raw = value.encode()
        return b"\x1c\x02" + bytes([dataset]) + struct.pack(">H", len(raw)) + raw

    iim = record(55, date) + record(60, time) + b"".join(record(25, k) for k in keywords)
    if len(iim) % 2:
        iim += b"\x00"
    return (
        b"Photoshop 3.0\x00"
        + b"8BIM"
        + struct.pack(">H", 0x0404)
        + b"\x00\x00"
        + struct.pack(">I", len(iim))
        + iim
    )


def xmp_packet(**props: str) -> str:
    attrs = " ".join(f'{k.replace("_", ":", 1)}="{v}"' for k, v in props.items())
    return (
        '<?xpacket begin="" id="W5M0MpCehiHzreSzNTczkc9d"?><x:xmpmeta xmlns:x="adobe:ns:meta/">'
        '<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">'
        f'<rdf:Description rdf:about="" {attrs}/></rdf:RDF></x:xmpmeta><?xpacket end="w"?>'
    )


def png(
    *, exif: bytes | None = None, xmp: str | None = None, width: int = 8, height: int = 6
) -> bytes:
    def chunk(kind: bytes, body: bytes) -> bytes:
        return (
            struct.pack(">I", len(body))
            + kind
            + body
            + struct.pack(">I", zlib.crc32(kind + body) & 0xFFFFFFFF)
        )

    out = b"\x89PNG\r\n\x1a\n" + chunk(
        b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    )
    if exif is not None:
        out += chunk(b"eXIf", exif)
    if xmp is not None:
        out += chunk(b"iTXt", b"XML:com.adobe.xmp\x00\x00\x00\x00\x00" + xmp.encode())
    raw = b"".join(b"\x00" + b"\x10\x20\x30" * width for _ in range(height))
    return out + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b"")


def webp(*, exif: bytes | None = None, width: int = 40, height: int = 30) -> bytes:
    def chunk(kind: bytes, body: bytes) -> bytes:
        return kind + struct.pack("<I", len(body)) + body + (b"\x00" if len(body) % 2 else b"")

    flags = 0x08 if exif else 0
    vp8x = (
        bytes([flags, 0, 0, 0])
        + (width - 1).to_bytes(3, "little")
        + (height - 1).to_bytes(3, "little")
    )
    body = b"WEBP" + chunk(b"VP8X", vp8x)
    if exif:
        body += chunk(b"EXIF", exif)
    return b"RIFF" + struct.pack("<I", len(body)) + body


# --- ISO-BMFF ----------------------------------------------------------------------------------


def box(kind: bytes, payload: bytes = b"") -> bytes:
    return struct.pack(">I4s", 8 + len(payload), kind) + payload


def full(kind: bytes, payload: bytes, version: int = 0, flags: int = 0) -> bytes:
    return box(kind, bytes([version]) + flags.to_bytes(3, "big") + payload)


QT_EPOCH = datetime(1904, 1, 1, tzinfo=UTC)


def qt_seconds(when: datetime) -> int:
    return int((when - QT_EPOCH).total_seconds())


def mvhd(created: datetime | None, duration_s: int = 5, timescale: int = 1000) -> bytes:
    secs = qt_seconds(created) if created else 0
    payload = struct.pack(">IIII", secs, secs, timescale, duration_s * timescale)
    return full(b"mvhd", payload + b"\x00" * 80)


def tkhd(width: int, height: int, rotation: int = 0, created: datetime | None = None) -> bytes:
    secs = qt_seconds(created) if created else 0
    one = 0x10000
    matrices = {
        0: (one, 0, 0, 0, one, 0),
        90: (0, one, 0, -one & 0xFFFFFFFF, 0, 0),
        270: (0, -one & 0xFFFFFFFF, 0, one, 0, 0),
    }
    a, b, _u, c, d, _v = matrices[rotation]
    matrix = struct.pack(">9I", a, b, 0, c, d, 0, 0, 0, 0x40000000)
    head = struct.pack(">IIII", secs, secs, 1, 0) + struct.pack(">I", 5000) + b"\x00" * 8
    head += struct.pack(">HHHH", 0, 0, 0, 0)
    return full(b"tkhd", head + matrix + struct.pack(">II", width << 16, height << 16), flags=7)


def trak(
    handler: bytes, codec: bytes | None, width: int = 0, height: int = 0, rotation: int = 0
) -> bytes:
    hdlr = full(b"hdlr", b"\x00" * 4 + handler + b"\x00" * 12 + b"x\x00")
    stsd_body = struct.pack(">I", 1) + box(codec or b"mp4a", b"\x00" * 24)
    minf = box(b"minf", box(b"stbl", full(b"stsd", stsd_body)))
    mdia = box(b"mdia", hdlr + minf)
    return box(b"trak", tkhd(width, height, rotation) + mdia)


def apple_keys(items: dict[str, str]) -> bytes:
    keys = b"".join(box(b"mdta", k.encode()) for k in items)
    keys_box = full(b"keys", struct.pack(">I", len(items)) + keys)
    ilst = b""
    for i, value in enumerate(items.values(), start=1):
        data = box(b"data", struct.pack(">II", 1, 0) + value.encode())
        ilst += struct.pack(">I", 8 + len(data)) + struct.pack(">I", i) + data
    hdlr = full(b"hdlr", b"\x00" * 4 + b"mdta" + b"\x00" * 12 + b"\x00")
    return full(b"meta", hdlr + keys_box + box(b"ilst", ilst))


def moov(
    created: datetime | None,
    *,
    width: int = 1920,
    height: int = 1080,
    rotation: int = 0,
    audio: bool = True,
    apple: dict[str, str] | None = None,
    xyz: str | None = None,
    duration_s: int = 5,
) -> bytes:
    body = mvhd(created, duration_s) + trak(b"vide", b"avc1", width, height, rotation)
    if audio:
        body += trak(b"soun", b"mp4a")
    if xyz:
        text = xyz.encode()
        body += box(b"udta", box(b"\xa9xyz", struct.pack(">HH", len(text), 0x15C7) + text))
    if apple:
        body += apple_keys(apple)
    return box(b"moov", body)


def mp4(moov_box: bytes, *, moov_at_end: bool, mdat_size: int = 0, brand: bytes = b"isom") -> bytes:
    ftyp = box(b"ftyp", brand + b"\x00\x00\x02\x00" + brand + b"iso2")
    mdat = box(b"mdat", bytes(i % 251 for i in range(mdat_size)))
    return ftyp + mdat + moov_box if moov_at_end else ftyp + moov_box + mdat


def heic(exif: bytes, *, width: int = 4032, height: int = 3024, rotation: int = 0) -> bytes:
    """A HEIC-shaped file: ftyp, meta (hdlr, pitm, iinf, iloc, iprp) and an mdat with the Exif
    item. The image item itself is not real; only the metadata structure is."""
    ftyp = box(b"ftyp", b"heic" + b"\x00" * 4 + b"mif1heic")
    exif_item = struct.pack(">I", 6) + b"Exif\x00\x00" + exif

    def meta(mdat_payload_offset: int) -> bytes:
        hdlr = full(b"hdlr", b"\x00" * 4 + b"pict" + b"\x00" * 12 + b"\x00")
        pitm = full(b"pitm", struct.pack(">H", 1))
        infe1 = full(b"infe", struct.pack(">HH4s", 1, 0, b"hvc1") + b"\x00", version=2)
        infe2 = full(b"infe", struct.pack(">HH4s", 2, 0, b"Exif") + b"\x00", version=2)
        iinf = full(b"iinf", struct.pack(">H", 2) + infe1 + infe2)
        iloc = full(
            b"iloc",
            bytes([0x44, 0x00])
            + struct.pack(">H", 1)
            + struct.pack(">HHH", 2, 0, 1)
            + struct.pack(">II", mdat_payload_offset, len(exif_item)),
        )
        ispe = full(b"ispe", struct.pack(">II", width, height))
        irot = box(b"irot", bytes([rotation]))
        iprp = box(b"iprp", box(b"ipco", ispe + irot))
        return full(b"meta", hdlr + pitm + iinf + iloc + iprp)

    meta_len = len(meta(0))
    payload_offset = len(ftyp) + meta_len + 8
    return ftyp + meta(payload_offset) + box(b"mdat", exif_item)


@dataclass
class CountingReader:
    """A ranged reader over bytes that records what was asked of it."""

    data: bytes
    calls: list[tuple[int, int]] = field(default_factory=list)

    @property
    def read(self) -> Callable[[int, int], Awaitable[bytes]]:
        async def read(offset: int, length: int) -> bytes:
            self.calls.append((offset, length))
            return self.data[offset : offset + length]

        return read

    @property
    def bytes_read(self) -> int:
        return sum(min(n, len(self.data) - o) for o, n in self.calls)
