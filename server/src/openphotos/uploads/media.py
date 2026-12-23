"""Which files can be uploaded, and what they are (03-architecture.md sections 8.1 and 9.4).

The extension decides. Browsers often send an empty type or ``application/octet-stream`` for
HEIC, RAW and some video containers, and the type they do send is a guess from the extension
anyway. So the server keeps one canonical MIME type per extension and accepts the client's type
only if it is generic or of the same family; a contradiction (``photo.jpg`` sent as
``video/mp4``) is refused. Decoders look at the bytes later and fail cleanly on a mislabelled
file (OP-022 runs them in subprocesses).

RAW files are photos with ``is_raw`` set (8.1). The list follows the decoders in 9.4: libvips
formats, libheif for HEIC/HEIF and AVIF, LibRaw for RAW, ffmpeg for video.

Some cinema cameras record in formats that nothing here can open (``NO_DECODER``). They are kept
like any other file, downloaded and exported, and have no preview.

The client offers the same list (``src/upload/files.ts``); ``src/upload/formats.test.ts`` compares
the two.
"""

import unicodedata
from dataclasses import dataclass
from pathlib import PurePosixPath, PureWindowsPath


@dataclass(frozen=True, slots=True)
class MediaType:
    mime: str  # canonical, stored on the asset
    kind: str  # "photo" or "video"
    is_raw: bool = False


def _photo(mime: str) -> MediaType:
    return MediaType(mime, "photo")


def _raw(mime: str) -> MediaType:
    return MediaType(mime, "photo", is_raw=True)


def _video(mime: str) -> MediaType:
    return MediaType(mime, "video")


EXTENSIONS: dict[str, MediaType] = {
    # Images (libvips; libheif for HEIC/HEIF/AVIF)
    "jpg": _photo("image/jpeg"),
    "jpeg": _photo("image/jpeg"),
    "jpe": _photo("image/jpeg"),
    "jfif": _photo("image/jpeg"),
    "png": _photo("image/png"),
    "gif": _photo("image/gif"),
    "webp": _photo("image/webp"),
    "tif": _photo("image/tiff"),
    "tiff": _photo("image/tiff"),
    "heic": _photo("image/heic"),
    "heif": _photo("image/heif"),
    "hif": _photo("image/heif"),
    "avif": _photo("image/avif"),
    # RAW (LibRaw)
    "dng": _raw("image/x-adobe-dng"),
    "cr2": _raw("image/x-canon-cr2"),
    "cr3": _raw("image/x-canon-cr3"),
    "crw": _raw("image/x-canon-crw"),
    "nef": _raw("image/x-nikon-nef"),
    "nrw": _raw("image/x-nikon-nrw"),
    "arw": _raw("image/x-sony-arw"),
    "srf": _raw("image/x-sony-srf"),
    "sr2": _raw("image/x-sony-sr2"),
    "raf": _raw("image/x-fuji-raf"),
    "orf": _raw("image/x-olympus-orf"),
    "ori": _raw("image/x-olympus-ori"),
    "rw2": _raw("image/x-panasonic-rw2"),
    "raw": _raw("image/x-panasonic-raw"),
    "rwl": _raw("image/x-leica-rwl"),
    "pef": _raw("image/x-pentax-pef"),
    "ptx": _raw("image/x-pentax-ptx"),
    "srw": _raw("image/x-samsung-srw"),
    "x3f": _raw("image/x-sigma-x3f"),
    "3fr": _raw("image/x-hasselblad-3fr"),
    "fff": _raw("image/x-hasselblad-fff"),
    "iiq": _raw("image/x-phaseone-iiq"),
    "erf": _raw("image/x-epson-erf"),
    "kdc": _raw("image/x-kodak-kdc"),
    "dcr": _raw("image/x-kodak-dcr"),
    "k25": _raw("image/x-kodak-k25"),
    "mrw": _raw("image/x-minolta-mrw"),
    "mos": _raw("image/x-leaf-mos"),
    "mef": _raw("image/x-mamiya-mef"),
    "gpr": _raw("image/x-gopro-gpr"),
    # Video (ffmpeg)
    "mp4": _video("video/mp4"),
    "m4v": _video("video/x-m4v"),
    "mov": _video("video/quicktime"),
    "qt": _video("video/quicktime"),
    "mkv": _video("video/x-matroska"),
    "webm": _video("video/webm"),
    "avi": _video("video/x-msvideo"),
    "mts": _video("video/mp2t"),
    "m2ts": _video("video/mp2t"),
    "m2t": _video("video/mp2t"),
    "tod": _video("video/mp2t"),
    "mpg": _video("video/mpeg"),
    "mpeg": _video("video/mpeg"),
    "mxf": _video("video/mxf"),
    "3gp": _video("video/3gpp"),
    "3g2": _video("video/3gpp2"),
    # Cinema RAW (stored without a preview)
    "braw": _video("video/x-braw"),
    "r3d": _video("video/x-r3d"),
    "crm": _video("video/x-canon-crm"),
    "nev": _video("video/x-nikon-nev"),
}

# Formats the image has no decoder for: ffmpeg cannot open them, or opens them and finds a codec
# it does not have.
NO_DECODER = frozenset({"video/x-braw", "video/x-r3d", "video/x-canon-crm", "video/x-nikon-nev"})

GENERIC_TYPES = frozenset({"", "application/octet-stream", "binary/octet-stream"})

# The family a client-sent type must belong to. Browsers name RAW and video types
# inconsistently (``image/x-panasonic-raw``, ``video/vnd.dlna.mpeg-tts``), so only the family
# is compared: an image extension sent as ``video/*`` or ``text/html`` is refused.
FAMILIES = {"photo": "image/", "video": "video/"}
# Registered names outside the family.
ALIASES = {"video/mxf": "application/mxf"}

MAX_FILE_NAME = 255


class UnsupportedMedia(ValueError):  # noqa: N818
    """The file is not a photo, RAW or video type OpenPhotos stores."""


class BadFileName(ValueError):  # noqa: N818
    pass


def clean_file_name(name: str) -> str:
    """The base name the client gave, NFC-normalised. Path separators and control characters
    are refused rather than stripped, so the stored name is exactly what the user chose."""
    name = unicodedata.normalize("NFC", name.strip())
    if not name or len(name) > MAX_FILE_NAME:
        raise BadFileName(f"the file name must be 1 to {MAX_FILE_NAME} characters")
    if any(unicodedata.category(ch) in ("Cc", "Cf", "Zl", "Zp") for ch in name):
        raise BadFileName("the file name contains control characters")
    if PurePosixPath(name).name != name or PureWindowsPath(name).name != name:
        raise BadFileName("send the file name without a folder")
    if name in (".", ".."):
        raise BadFileName("not a file name")
    return name


def extension(name: str) -> str:
    _, dot, ext = name.rpartition(".")
    return ext.lower() if dot else ""


def classify(file_name: str, client_mime: str | None) -> MediaType:
    """The media type for an upload, or ``UnsupportedMedia``."""
    media = EXTENSIONS.get(extension(file_name))
    if media is None:
        raise UnsupportedMedia("this file type is not supported")
    mime = (client_mime or "").split(";", 1)[0].strip().lower()
    if (
        mime in GENERIC_TYPES
        or mime.startswith(FAMILIES[media.kind])
        or mime == ALIASES.get(media.mime)
    ):
        return media
    raise UnsupportedMedia(f"the file name says {media.mime}, but the file was sent as {mime}")
