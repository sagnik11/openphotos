"""A small, bounded TIFF/EXIF reader.

Written for hostile input: every read is bounds-checked, IFD chains and sub-IFDs are visited at
most once, entry and value counts are capped, and nothing here raises on malformed data (a bad
entry is skipped, a bad IFD ends that IFD). Binary values (``UNDEFINED`` blobs, MakerNote,
serial numbers) are never returned.

``parse_tiff(data)`` returns ``{"IFD0": {...}, "Exif": {...}, "GPS": {...}}`` with tag names as
keys; values are ``int``, ``float``, ``str`` or short tuples of those.
"""

import struct
from typing import Any

MAX_ENTRIES = 1024  # per IFD
MAX_VALUES = 64  # numeric values kept per tag
MAX_STRING = 4096
MAX_SUB_IFDS = 8

# (struct code, size) for the types we read; RATIONAL types are handled separately.
_TYPES: dict[int, tuple[str, int]] = {
    1: ("B", 1),
    3: ("H", 2),
    4: ("I", 4),
    6: ("b", 1),
    8: ("h", 2),
    9: ("i", 4),
    11: ("f", 4),
    12: ("d", 8),
    13: ("I", 4),
}
_ASCII, _UNDEFINED, _RATIONAL, _SRATIONAL = 2, 7, 5, 10
_SIZES = {1: 1, 2: 1, 3: 2, 4: 4, 5: 8, 6: 1, 7: 1, 8: 2, 9: 4, 10: 8, 11: 4, 12: 8, 13: 4}

IFD0_TAGS = {
    0x0100: "ImageWidth",
    0x0101: "ImageLength",
    0x010E: "ImageDescription",
    0x010F: "Make",
    0x0110: "Model",
    0x0112: "Orientation",
    0x011A: "XResolution",
    0x011B: "YResolution",
    0x0128: "ResolutionUnit",
    0x0131: "Software",
    0x0132: "DateTime",
    0x013B: "Artist",
    0x8298: "Copyright",
    0x0213: "YCbCrPositioning",
}
EXIF_TAGS = {
    0x829A: "ExposureTime",
    0x829D: "FNumber",
    0x8822: "ExposureProgram",
    0x8827: "ISO",
    0x8830: "SensitivityType",
    0x8832: "RecommendedExposureIndex",
    0x8833: "ISOSpeed",
    0x9000: "ExifVersion",
    0x9003: "DateTimeOriginal",
    0x9004: "DateTimeDigitized",
    0x9010: "OffsetTime",
    0x9011: "OffsetTimeOriginal",
    0x9012: "OffsetTimeDigitized",
    0x9201: "ShutterSpeedValue",
    0x9202: "ApertureValue",
    0x9203: "BrightnessValue",
    0x9204: "ExposureBiasValue",
    0x9205: "MaxApertureValue",
    0x9207: "MeteringMode",
    0x9208: "LightSource",
    0x9209: "Flash",
    0x920A: "FocalLength",
    0x9286: "UserComment",
    0x9290: "SubSecTime",
    0x9291: "SubSecTimeOriginal",
    0x9292: "SubSecTimeDigitized",
    0xA001: "ColorSpace",
    0xA002: "PixelXDimension",
    0xA003: "PixelYDimension",
    0xA401: "CustomRendered",
    0xA402: "ExposureMode",
    0xA403: "WhiteBalance",
    0xA404: "DigitalZoomRatio",
    0xA405: "FocalLengthIn35mmFilm",
    0xA406: "SceneCaptureType",
    0xA432: "LensSpecification",
    0xA433: "LensMake",
    0xA434: "LensModel",
}
GPS_TAGS = {
    0x00: "GPSVersionID",
    0x01: "GPSLatitudeRef",
    0x02: "GPSLatitude",
    0x03: "GPSLongitudeRef",
    0x04: "GPSLongitude",
    0x05: "GPSAltitudeRef",
    0x06: "GPSAltitude",
    0x07: "GPSTimeStamp",
    0x08: "GPSSatellites",
    0x0A: "GPSMeasureMode",
    0x0B: "GPSDOP",
    0x0C: "GPSSpeedRef",
    0x0D: "GPSSpeed",
    0x10: "GPSImgDirectionRef",
    0x11: "GPSImgDirection",
    0x12: "GPSMapDatum",
    0x1D: "GPSDateStamp",
}
# Never reported: binary, or identifying a device rather than describing a photo.
_SKIP = {0x927C, 0xA431, 0xA435, 0xC62F, 0x02BC, 0x83BB, 0x8649, 0x8773, 0xA300, 0xA301, 0xA302}
_POINTERS = {0x8769: "Exif", 0x8825: "GPS"}
_ALL_VERSIONS = {0x9000, 0xA000}  # ExifVersion / FlashpixVersion: 4 ASCII digits stored as bytes


class _Reader:
    def __init__(self, data: bytes, order: str) -> None:
        self.data = data
        self.order = order

    def unpack(self, fmt: str, offset: int) -> tuple[Any, ...] | None:
        full = self.order + fmt
        size = struct.calcsize(full)
        if offset < 0 or offset + size > len(self.data):
            return None
        return struct.unpack_from(full, self.data, offset)


def _decode_text(raw: bytes) -> str:
    return raw.split(b"\x00", 1)[0].decode("utf-8", "replace").strip()[:MAX_STRING]


def _read_value(r: _Reader, tag: int, typ: int, count: int, value_pos: int) -> Any:
    size = _SIZES.get(typ)
    if size is None or count <= 0:
        return None
    total = size * count
    pos = value_pos if total <= 4 else None
    if pos is None:
        got = r.unpack("I", value_pos)
        if got is None:
            return None
        pos = got[0]
    if pos < 0 or pos + total > len(r.data):
        return None
    if typ == _ASCII:
        return _decode_text(r.data[pos : pos + min(total, MAX_STRING)])
    if typ == _UNDEFINED:
        raw = r.data[pos : pos + min(total, 64)]
        if tag in _ALL_VERSIONS and raw.isascii() and raw.isalnum():
            return raw.decode("ascii")
        if tag == 0x9286 and len(raw) > 8:  # UserComment: 8-byte charset prefix
            return _decode_text(r.data[pos + 8 : pos + min(total, MAX_STRING)])
        return None  # binary: dropped
    n = min(count, MAX_VALUES)
    values: list[Any] = []
    if typ in (_RATIONAL, _SRATIONAL):
        code = "II" if typ == _RATIONAL else "ii"
        for i in range(n):
            pair = r.unpack(code, pos + 8 * i)
            if pair is None:
                break
            num, den = pair
            values.append(num / den if den else None)
    else:
        code, width = _TYPES[typ]
        for i in range(n):
            got = r.unpack(code, pos + width * i)
            if got is None:
                break
            value = got[0]
            if isinstance(value, float) and (
                value != value or value in (float("inf"), -float("inf"))
            ):
                value = None
            values.append(value)
    if not values:
        return None
    return values[0] if len(values) == 1 else tuple(values)


def _parse_ifd(
    r: _Reader, offset: int, names: dict[int, str], seen: set[int], out: dict[str, Any]
) -> tuple[dict[int, int], int | None]:
    """Fill ``out`` from one IFD. Returns ``({pointer tag: offset}, next IFD offset)``."""
    pointers: dict[int, int] = {}
    if offset in seen:
        return pointers, None
    seen.add(offset)
    head = r.unpack("H", offset)
    if head is None:
        return pointers, None
    count = min(head[0], MAX_ENTRIES)
    for i in range(count):
        entry_pos = offset + 2 + 12 * i
        entry = r.unpack("HHI", entry_pos)
        if entry is None:
            return pointers, None
        tag, typ, n = entry
        if tag in _POINTERS and typ in (4, 13, 3):
            ptr = r.unpack("I" if typ != 3 else "H", entry_pos + 8)
            if ptr is not None:
                pointers[tag] = ptr[0]
            continue
        if tag in _SKIP:
            continue
        value = _read_value(r, tag, typ, n, entry_pos + 8)
        if value is not None:
            out[names.get(tag, f"Tag0x{tag:04X}")] = value
    nxt = r.unpack("I", offset + 2 + 12 * count)
    return pointers, (nxt[0] if nxt else None)


def _largest_sub_ifd(r: _Reader, result: dict[str, dict[str, Any]], seen: set[int]) -> None:
    """RAW files keep the picture or the sensor data in SubIFDs (tag 0x014A) while IFD0 is a small
    thumbnail (NEF, ARW) or a preview (DNG). When one is larger than IFD0, report its size as
    ``result["Image"]``. At most ``MAX_SUB_IFDS`` are read, each once."""
    ifd0 = result.get("IFD0", {})
    pointers = ifd0.get("Tag0x014A")
    if pointers is None:
        return
    offsets = pointers if isinstance(pointers, tuple) else (pointers,)
    best: tuple[Any, Any] = (ifd0.get("ImageWidth"), ifd0.get("ImageLength"))
    area = 0
    if isinstance(best[0], int) and isinstance(best[1], int):
        area = best[0] * best[1]
    for offset in offsets[:MAX_SUB_IFDS]:
        if not isinstance(offset, int):
            continue
        sub: dict[str, Any] = {}
        _parse_ifd(r, offset, IFD0_TAGS, seen, sub)
        w, h = sub.get("ImageWidth"), sub.get("ImageLength")
        if not (isinstance(w, int) and isinstance(h, int) and 0 < w < 2**24 and 0 < h < 2**24):
            continue
        if w * h > area:
            area, best = w * h, (w, h)
    if best != (ifd0.get("ImageWidth"), ifd0.get("ImageLength")):
        result["Image"] = {"ImageWidth": best[0], "ImageLength": best[1]}


def parse_tiff(data: bytes, *, root: str = "IFD0") -> dict[str, dict[str, Any]]:
    """Parse a TIFF structure (header at ``data[0]``). ``root`` names the first IFD, so a bare
    Exif IFD or GPS IFD (as in Canon CR3 boxes) can be read with ``root="Exif"``/``"GPS"``.
    Returns whatever could be read; never raises."""
    result: dict[str, dict[str, Any]] = {}
    try:
        if len(data) < 8:
            return result
        if data[:2] == b"II":
            order = "<"
        elif data[:2] == b"MM":
            order = ">"
        else:
            return result
        r = _Reader(data, order)
        magic = r.unpack("H", 2)
        # 42 is TIFF; 0x4F52/0x5352 are Olympus ORF, 0x55 is Panasonic RW2 (same IFD layout).
        if magic is None or magic[0] not in (42, 0x4F52, 0x5352, 0x55):
            return result
        first = r.unpack("I", 4)
        if first is None:
            return result
        seen: set[int] = set()
        sub_budget = [MAX_SUB_IFDS]

        def walk(kind: str, offset: int, names: dict[int, str], depth: int) -> int | None:
            out = result.setdefault(kind, {})
            pointers, nxt = _parse_ifd(r, offset, names, seen, out)
            if depth < 2:
                for tag, target in pointers.items():
                    if sub_budget[0] <= 0:
                        break
                    sub_budget[0] -= 1
                    sub = _POINTERS[tag]
                    walk(sub, target, GPS_TAGS if sub == "GPS" else EXIF_TAGS, depth + 1)
            return nxt

        names = {"IFD0": IFD0_TAGS, "Exif": EXIF_TAGS, "GPS": GPS_TAGS}.get(root, IFD0_TAGS)
        walk(root, first[0], names, 0)
        if root == "IFD0":
            _largest_sub_ifd(r, result, seen)
    except (struct.error, RecursionError, MemoryError, ValueError):
        pass
    return {k: v for k, v in result.items() if v}


def gps_coordinates(gps: dict[str, Any]) -> tuple[float, float, float | None] | None:
    """(lat, lon, alt) in decimal degrees and metres, or None when absent or implausible.
    A position of exactly (0, 0) is treated as "no fix"."""

    def degrees(value: Any, ref: Any, negative: str, limit: float) -> float | None:
        if not isinstance(value, tuple) or len(value) != 3 or None in value:
            return None
        try:
            deg = float(value[0]) + float(value[1]) / 60 + float(value[2]) / 3600
        except (TypeError, ValueError):
            return None
        if not (0 <= deg <= limit):
            return None
        return -deg if isinstance(ref, str) and ref.upper().startswith(negative) else deg

    lat = degrees(gps.get("GPSLatitude"), gps.get("GPSLatitudeRef"), "S", 90)
    lon = degrees(gps.get("GPSLongitude"), gps.get("GPSLongitudeRef"), "W", 180)
    if lat is None or lon is None or (lat == 0 and lon == 0):
        return None
    alt = gps.get("GPSAltitude")
    altitude: float | None = None
    if isinstance(alt, (int, float)) and abs(alt) < 100_000:
        below = gps.get("GPSAltitudeRef")
        altitude = -float(alt) if below in (1, b"\x01") else float(alt)
    return lat, lon, altitude
