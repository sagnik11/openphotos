"""Metadata extraction: sniff the format, read only what is needed, return one ``Extracted``.

``extract_metadata(read, size)`` takes a ranged reader (``read(offset, length)``), so the caller
decides where bytes come from (the decrypting object store, or a ``bytes`` in tests). It reads:

* JPEG, WebP, TIFF-based RAW (DNG, NEF, ARW, CR2, ORF, RW2): the first ``HEAD_BYTES``;
* PNG: chunk headers up to the first ``IDAT``;
* MP4/MOV/3GP/HEIC/AVIF: top-level box headers, then ``moov`` or ``meta`` only (wherever they are);
* Fuji RAF: the embedded JPEG;
* Canon CR3: the CMT boxes (EXIF IFD0, Exif and GPS IFDs) of the ``moov`` box.

Nothing here raises for malformed content: sections that fail are skipped and named in
``errors``. ``recognized`` is False when the bytes are none of the formats above; ``known`` is True
then if they are another format OpenPhotos stores (Matroska, AVI, MPEG, MXF, R3D, some old RAW).
"""

import json
import math
import struct
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from openphotos.media import bmff, embedded, images, tiff
from openphotos.media.bmff import Reader
from openphotos.media.containers import container_of
from openphotos.media.dates import DateCandidates, Stamp, parse_exif_datetime
from openphotos.media.rawscan import sniff_raw

HEAD_BYTES = 2 * 1024 * 1024
RAW_JSON_LIMIT = 48 * 1024
_STR_LIMIT = 512
_LIST_LIMIT = 64
_SOFT_ERRORS = (
    ValueError,
    struct.error,
    IndexError,
    OverflowError,
    UnicodeError,
    TypeError,
    KeyError,
)
PARSER_VERSION = "1"


@dataclass
class Gps:
    lat: float
    lon: float
    alt: float | None = None
    direction: float | None = None


@dataclass
class Extracted:
    format: str = "unknown"
    recognized: bool = False
    known: bool = False  # not ``recognized``, but a format we store and read no metadata from
    make: str | None = None
    model: str | None = None
    lens: str | None = None
    software: str | None = None
    exposure_time: float | None = None
    f_number: float | None = None
    iso: int | None = None
    focal_length: float | None = None
    focal_length_35mm: float | None = None
    width: int | None = None  # as stored, before orientation
    height: int | None = None
    orientation: int | None = None
    gps: Gps | None = None
    duration_ms: int | None = None
    video_codec: str | None = None
    has_audio: bool | None = None
    dates: DateCandidates = field(default_factory=DateCandidates)
    raw: dict[str, Any] = field(default_factory=dict)
    errors: list[str] = field(default_factory=list)

    def oriented_size(self) -> tuple[int, int] | None:
        """(width, height) as displayed: swapped for orientations 5 to 8."""
        if not self.width or not self.height:
            return None
        if self.orientation in (5, 6, 7, 8):
            return self.height, self.width
        return self.width, self.height


# --- Raw dump ----------------------------------------------------------------------------------


def _clean(value: Any, depth: int = 0) -> Any:
    """JSON-safe copy: binary dropped, strings and lists capped, NaN/inf to None."""
    if depth > 6 or isinstance(value, (bytes, bytearray, memoryview)):
        return None
    if isinstance(value, bool) or value is None:
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, int):
        return value if abs(value) < 2**63 else None
    if isinstance(value, str):
        return value.replace("\x00", "")[:_STR_LIMIT]
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, dict):
        out = {}
        for k, v in list(value.items())[:512]:
            cleaned = _clean(v, depth + 1)
            if cleaned is not None:
                out[str(k)[:128].replace("\x00", "")] = cleaned
        return out
    if isinstance(value, (list, tuple)):
        return [c for v in value[:_LIST_LIMIT] if (c := _clean(v, depth + 1)) is not None]
    return None


def sanitize_raw(raw: dict[str, Any], limit: int = RAW_JSON_LIMIT) -> dict[str, Any]:
    """The tag dump as stored in ``asset_metadata.raw``: JSON-safe and at most ``limit`` bytes
    when serialized (largest sections are dropped first, and ``_truncated`` lists them)."""
    cleaned = _clean(raw)
    if not isinstance(cleaned, dict):
        return {}
    dropped: list[str] = []
    while len(json.dumps(cleaned)) > limit and cleaned:
        biggest = max(cleaned, key=lambda k: len(json.dumps(cleaned[k])))
        dropped.append(biggest)
        del cleaned[biggest]
    if dropped:
        cleaned["_truncated"] = dropped
    return cleaned


# --- Helpers -----------------------------------------------------------------------------------


def _num(value: Any) -> float | None:
    if isinstance(value, tuple):
        value = value[0] if value else None
    if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value):
        return float(value)
    return None


def _text(value: Any) -> str | None:
    return value.strip() or None if isinstance(value, str) else None


def _gps_utc(gps: dict[str, Any]) -> datetime | None:
    stamp, day = gps.get("GPSTimeStamp"), gps.get("GPSDateStamp")
    if not isinstance(stamp, tuple) or len(stamp) != 3 or None in stamp or not isinstance(day, str):
        return None
    try:
        y, mo, d = (int(p) for p in day.strip("\x00 ").replace("-", ":").split(":")[:3])
        h, mi, s = (float(p) for p in stamp)
        whole = int(s)
        return datetime(y, mo, d, int(h), int(mi), whole, int((s - whole) * 1e6), tzinfo=UTC)
    except (ValueError, TypeError):
        return None


def _apply_exif(out: Extracted, blob: bytes, dates: dict[str, Any]) -> None:
    parsed = tiff.parse_tiff(blob)
    if not parsed:
        out.errors.append("exif block unreadable")
        return
    _apply_parsed(out, parsed, dates)


def _crx_parsed(cmt: dict[bytes, bytes]) -> dict[str, dict[str, Any]]:
    """Canon CR3: CMT1 is a TIFF with IFD0, CMT2 one whose first IFD is the Exif IFD, CMT4 one
    whose first IFD is the GPS IFD (CMT3, the MakerNote, is not read)."""
    parsed: dict[str, dict[str, Any]] = {}
    if b"CMT1" in cmt:
        parsed.update(tiff.parse_tiff(cmt[b"CMT1"]))
    if b"CMT2" in cmt:
        parsed.update(tiff.parse_tiff(cmt[b"CMT2"], root="Exif"))
    if b"CMT4" in cmt:
        parsed.update(tiff.parse_tiff(cmt[b"CMT4"], root="GPS"))
    return parsed


def _apply_parsed(out: Extracted, parsed: dict[str, dict[str, Any]], dates: dict[str, Any]) -> None:
    ifd0, exif, gps = parsed.get("IFD0", {}), parsed.get("Exif", {}), parsed.get("GPS", {})
    out.raw["exif"] = parsed
    image = parsed.get("Image")  # a RAW's sensor or full picture, larger than IFD0's thumbnail
    if image and out.width is None:
        w, h = image.get("ImageWidth"), image.get("ImageLength")
        if isinstance(w, int) and isinstance(h, int):
            out.width, out.height = w, h
    out.make = out.make or _text(ifd0.get("Make"))
    out.model = out.model or _text(ifd0.get("Model"))
    out.software = out.software or _text(ifd0.get("Software"))
    out.lens = out.lens or _text(exif.get("LensModel"))
    out.exposure_time = out.exposure_time or _num(exif.get("ExposureTime"))
    out.f_number = out.f_number or _num(exif.get("FNumber"))
    iso = _num(exif.get("ISO"))
    if out.iso is None and iso is not None and 0 < iso < 10_000_000:
        out.iso = int(iso)
    out.focal_length = out.focal_length or _num(exif.get("FocalLength"))
    out.focal_length_35mm = out.focal_length_35mm or _num(exif.get("FocalLengthIn35mmFilm"))
    orientation = _num(ifd0.get("Orientation"))
    if out.orientation is None and orientation is not None and 1 <= orientation <= 8:
        out.orientation = int(orientation)
    if out.width is None or out.height is None:
        w = _num(exif.get("PixelXDimension")) or _num(ifd0.get("ImageWidth"))
        h = _num(exif.get("PixelYDimension")) or _num(ifd0.get("ImageLength"))
        if w and h and 0 < w < 2**24 and 0 < h < 2**24:
            out.width, out.height = int(w), int(h)
    coords = tiff.gps_coordinates(gps)
    if coords is not None and out.gps is None:
        direction = _num(gps.get("GPSImgDirection"))
        if direction is not None and not (0 <= direction <= 360):
            direction = None
        out.gps = Gps(
            coords[0], coords[1], coords[2], None if direction is None else direction % 360
        )
    dates["exif_original"] = parse_exif_datetime(
        _text(exif.get("DateTimeOriginal")),
        _text(exif.get("SubSecTimeOriginal")),
        _text(exif.get("OffsetTimeOriginal")),
    )
    dates["exif_digitized"] = parse_exif_datetime(
        _text(exif.get("DateTimeDigitized")),
        _text(exif.get("SubSecTimeDigitized")),
        _text(exif.get("OffsetTimeDigitized")),
    )
    dates["exif_modified"] = parse_exif_datetime(
        _text(ifd0.get("DateTime")), _text(exif.get("SubSecTime")), _text(exif.get("OffsetTime"))
    )
    dates["gps_utc"] = _gps_utc(gps)


def _apply_parts(out: Extracted, parts: images.ImageParts, dates: dict[str, Any]) -> None:
    if not parts.complete:
        out.errors.append("image structure truncated or invalid")
    if parts.width and parts.height and 0 < parts.width < 2**24 and 0 < parts.height < 2**24:
        out.width, out.height = parts.width, parts.height
    if parts.exif:
        try:
            _apply_exif(out, parts.exif, dates)
        except _SOFT_ERRORS as exc:
            out.errors.append(f"exif: {type(exc).__name__}")
    if parts.xmp:
        props = embedded.parse_xmp(parts.xmp)
        if props:
            out.raw["xmp"] = props
            dates["xmp"] = embedded.xmp_stamp(props)
            out.make = out.make or _text(props.get("tiff:Make"))
            out.model = out.model or _text(props.get("tiff:Model"))
    if parts.iptc:
        iptc = embedded.parse_iptc_block(parts.iptc)
        if iptc:
            out.raw["iptc"] = iptc
            dates["iptc"] = embedded.iptc_stamp(iptc)


def _apply_video(out: Extracted, video: bmff.VideoInfo, dates: dict[str, Any]) -> None:
    out.duration_ms = video.duration_ms
    out.video_codec = video.codec
    out.has_audio = video.has_audio
    if video.width and video.height:
        out.width, out.height = video.width, video.height
    out.make = out.make or video.make
    out.model = out.model or video.model
    if video.gps:
        out.gps = Gps(*video.gps)
    dates["container_utc"] = video.creation_utc
    dates["container_local"] = video.creation_local
    out.raw["quicktime"] = video.raw


async def _read_clamped(read: Reader, offset: int, length: int, size: int) -> bytes:
    if offset >= size or length <= 0:
        return b""
    return await read(offset, min(length, size - offset))


async def extract_metadata(read: Reader, size: int) -> Extracted:
    """Read what is needed from a file of ``size`` bytes. Storage errors from ``read``
    propagate; malformed content never raises."""
    out = Extracted()
    dates: dict[str, Any] = {}
    sniff = await _read_clamped(read, 0, 64, size)
    try:
        await _dispatch(out, read, size, sniff, dates)
    except _SOFT_ERRORS as exc:
        out.errors.append(f"{out.format}: {type(exc).__name__}: {exc}"[:200])
    out.dates = DateCandidates(
        **{k: v for k, v in dates.items() if v is not None},
        gps_position=(out.gps.lat, out.gps.lon) if out.gps else None,
    )
    out.raw["format"] = out.format
    if out.errors:
        out.raw["errors"] = out.errors[:16]
    return out


async def _dispatch(
    out: Extracted, read: Reader, size: int, sniff: bytes, dates: dict[str, Any]
) -> None:
    if sniff[:3] == b"\xff\xd8\xff":
        out.format, out.recognized = "jpeg", True
        _apply_parts(out, images.parse_jpeg(await _read_clamped(read, 0, HEAD_BYTES, size)), dates)
    elif sniff[:8] == b"\x89PNG\r\n\x1a\n":
        out.format, out.recognized = "png", True
        _apply_parts(out, await images.parse_png(read, size), dates)
    elif sniff[:4] == b"RIFF" and sniff[8:12] == b"WEBP":
        out.format, out.recognized = "webp", True
        _apply_parts(out, images.parse_webp(await _read_clamped(read, 0, HEAD_BYTES, size)), dates)
    elif sniff[:4] in (b"GIF8",):
        out.format, out.recognized = "gif", True
        _apply_parts(out, images.parse_gif(sniff), dates)
    elif sniff[:2] in (b"II", b"MM") and _is_tiff_magic(sniff):
        out.format, out.recognized = "tiff", True
        head = await _read_clamped(read, 0, HEAD_BYTES, size)
        _apply_parts(out, images.ImageParts(exif=head), dates)
    elif sniff.startswith(b"FUJIFILMCCD-RAW"):
        out.format, out.recognized = "raf", True
        header = await _read_clamped(read, 0, 96, size)  # the offsets are past the 64-byte sniff
        offset, length = struct.unpack_from(">II", header.ljust(96, b"\x00"), 84)
        jpeg = await _read_clamped(read, offset, min(length, HEAD_BYTES), size)
        _apply_parts(out, images.parse_jpeg(jpeg), dates)
    elif sniff[4:8] == b"ftyp" or sniff[4:8] in (b"moov", b"mdat", b"free", b"wide", b"skip"):
        out.format, out.recognized = "bmff", True
        result = await bmff.probe(read, size)
        out.errors.extend(result.errors)
        if result.crx:  # Canon CR3: EXIF lives in the CMT boxes
            parsed = _crx_parsed(result.crx)
            if parsed:
                _apply_parsed(out, parsed, dates)
            else:
                out.errors.append("cr3: no readable CMT boxes")
            result.video = None  # a CR3 has tracks, not a video
        if result.brand is not None:
            out.format = result.brand.decode("latin-1").strip() or "bmff"
        if result.heif is not None:
            heif = result.heif
            if heif.width and heif.height:
                out.width, out.height = heif.width, heif.height
            parts = images.ImageParts(exif=heif.exif, xmp=heif.xmp)
            _apply_parts(out, parts, dates)
            if out.orientation is None and heif.rotation:
                out.orientation = {1: 8, 2: 3, 3: 6}[heif.rotation]
        if result.video is not None:
            _apply_video(out, result.video, dates)
        if result.heif is None and result.video is None and result.brand != b"crx ":
            out.errors.append("no moov or meta box found")
            out.recognized = False
    else:
        head = await _read_clamped(read, 0, 4096, size)
        if found := container_of(head) or sniff_raw(head):
            out.format, out.known = found, True
        else:
            out.errors.append("unrecognized file format")


def _is_tiff_magic(sniff: bytes) -> bool:
    if len(sniff) < 8:
        return False
    order = "<" if sniff[:2] == b"II" else ">"
    return struct.unpack_from(order + "H", sniff, 2)[0] in (42, 0x4F52, 0x5352, 0x55)


__all__ = [
    "PARSER_VERSION",
    "Extracted",
    "Gps",
    "Stamp",
    "extract_metadata",
    "sanitize_raw",
]
