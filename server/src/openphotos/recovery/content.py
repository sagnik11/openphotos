"""What a file is and when it was taken, from its bytes alone.

Used for files no backup knows. The uploaded file is stored bit for bit, so whatever the camera
wrote into it is still there; only the name is lost.
"""

import asyncio
import logging
import struct
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from openphotos.media import rawscan, tiff
from openphotos.media.containers import container_of
from openphotos.media.dates import DateSource, resolve_capture_date
from openphotos.media.extract import extract_metadata

log = logging.getLogger("openphotos.recovery")

HEAD = 4096
START_BYTES = rawscan.HEAD_BYTES  # the directories of a RAW can be further in
UNKNOWN = "bin"
_EXTRACT_SECONDS = 60.0
_HEIF = (b"heic", b"heix", b"heim", b"heis", b"hevc", b"hevx", b"mif1", b"msf1", b"heif")
_AVIF = (b"avif", b"avis")
_MAKES = {
    "nikon": "nef",
    "sony": "arw",
    "pentax": "pef",
    "ricoh": "pef",
    "samsung": "srw",
    "hasselblad": "3fr",
    "phase one": "iiq",
    "seiko epson": "erf",
    "eastman kodak": "dcr",
    "kodak": "dcr",
    "leaf": "mos",
    "mamiya": "mef",
}
_DNG_VERSION = 0xC612
_SUB_IFDS = 0x014A


def _tags(data: bytes) -> set[int]:
    """The tags of the first directory."""
    order = "<" if data[:2] == b"II" else ">"
    at = struct.unpack_from(order + "I", data, 4)[0]
    count = struct.unpack_from(order + "H", data, at)[0]
    return {struct.unpack_from(order + "H", data, at + 2 + 12 * i)[0] for i in range(count)}


def _tiff_extension(data: bytes) -> str:
    """TIFF, or one of the many RAW formats that are TIFF inside."""
    magic = struct.unpack_from("<H" if data[:2] == b"II" else ">H", data, 2)[0]
    if magic in (0x4F52, 0x5352):
        return "orf"
    if magic == 0x55:
        return "rw2"
    if data[8:10] == b"CR":
        return "cr2"
    make = str(tiff.parse_tiff(data).get("IFD0", {}).get("Make", "")).lower()
    try:
        tags = _tags(data)
    except struct.error:  # the directory is further into the file, as in some cameras' RAW
        tags = {_SUB_IFDS}
    if _DNG_VERSION in tags:
        return "dng"
    # An edited TIFF names the camera too, but only a RAW keeps its pictures in sub-directories.
    if _SUB_IFDS in tags:
        for name, extension in _MAKES.items():
            if make.startswith(name):
                return extension
    return "tif"


def _bmff_extension(brand: bytes) -> str:
    if brand in _HEIF:
        return "heic"
    if brand in _AVIF:
        return "avif"
    if brand == b"qt  ":
        return "mov"
    if brand.startswith((b"M4V", b"m4v")):
        return "m4v"
    if brand.startswith(b"3gp"):
        return "3gp"
    if brand.startswith(b"3g2"):
        return "3g2"
    return "mp4"


def _sniff(data: bytes) -> str:
    head = data[:HEAD]
    if head.startswith(b"\xff\xd8\xff"):
        return "jpg"
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if head.startswith(b"GIF8"):
        return "gif"
    if head[:4] == b"RIFF":
        return {b"WEBP": "webp", b"AVI ": "avi"}.get(head[8:12], UNKNOWN)
    if raw := rawscan.sniff_raw(head):  # the other formats are named after their extension
        return _tiff_extension(data) if raw == "tiff" else raw
    if head[4:8] == b"ftyp":
        return _bmff_extension(head[8:12])
    if head[4:8] in (b"moov", b"mdat", b"wide", b"free", b"skip"):
        return "mov"  # QuickTime from before there was a file type box
    if head.startswith(b"\x1aE\xdf\xa3"):
        return "webm" if b"webm" in head[:64] else "mkv"
    if other := {"mpeg": "mpg", "mxf": "mxf", "r3d": "r3d"}.get(container_of(head) or ""):
        return other
    if head[:1] == b"G" and head[188:189] == b"G":
        return "mts"
    if head[4:5] == b"G" and head[196:197] == b"G":
        return "m2ts"
    return UNKNOWN


def extension(path: Path) -> str:
    """The usual extension for these bytes, without a dot; ``bin`` when nothing matches."""
    with path.open("rb") as handle:
        return extension_of(handle.read(START_BYTES))


def extension_of(start: bytes) -> str:
    """``extension`` for a file that begins with ``start``, its first ``START_BYTES``."""
    try:
        return _sniff(start)
    except (ValueError, struct.error, IndexError, TypeError):
        return "tif"  # only the TIFF branch parses anything


@dataclass(frozen=True, slots=True)
class Taken:
    local: datetime
    utc: datetime | None


async def taken(path: Path, size: int, stored: datetime) -> Taken | None:
    """When the file says it was taken, by the server's own rules. ``None`` if it does not."""

    async def read(offset: int, length: int) -> bytes:
        def work() -> bytes:
            with path.open("rb") as handle:
                handle.seek(offset)
                return handle.read(length)

        return await asyncio.to_thread(work)

    try:
        async with asyncio.timeout(_EXTRACT_SECONDS):
            found = await extract_metadata(read, size)
        date = resolve_capture_date(
            found.dates, file_name=None, client_modified_at=None, uploaded_at=stored
        )
    except Exception as exc:  # the file is recovered already; only its folder depends on this
        log.warning("could not read the date of a file: %s", type(exc).__name__)
        return None
    if date.source is DateSource.UPLOAD_TIME:
        return None
    return Taken(date.taken_at_local, date.taken_at_utc)
