"""Make the derivatives of one image: thumbnail, preview, placeholder and perceptual hash.

This module runs inside the sandboxed decoder child (``openphotos.media._decode_child``); the
server process never imports ``pyvips`` and never parses image bytes itself. It is pure: bytes in,
``Derived`` out, no files, no network, no database.

Pipeline (libvips, shrink-on-load, one thread):

1. Sniff the format from magic bytes and refuse anything that is not JPEG, PNG, WebP, GIF, TIFF,
   HEIC/HEIF or AVIF (SVG, PDF and the ImageMagick delegates never run on user data).
2. Read the header and refuse images over ``max_pixels`` before any pixel is decoded.
3. Decode to the preview size (2048 px, long edge, never enlarged) with EXIF orientation applied
   and colours converted to sRGB; the first frame or primary image of animated and multi-image
   files. The thumbnail (256 px) is made from that image.
4. Encode both as WebP (quality 80) with every metadata block stripped: no EXIF, GPS, XMP or ICC
   profile (the pixels are already sRGB).
5. From the oriented thumbnail: a 64-bit dHash (9 x 8 grey), the mean colour and a ThumbHash.
"""

from dataclasses import dataclass
from typing import Any

from openphotos.media.thumbhash import MAX_SIDE, rgba_to_thumbhash

THUMB_SIZE = 256
PREVIEW_SIZE = 2048
WEBP_QUALITY = 80
# Bump when the output of the pipeline changes (sizes, quality, hash algorithm) and call
# ``openphotos.jobs.rerun_stale(stage="thumb")``: the version is the ``thumb`` handler's version.
DERIVE_VERSION = f"1:t{THUMB_SIZE}:p{PREVIEW_SIZE}:q{WEBP_QUALITY}"

FORMATS = ("jpeg", "png", "webp", "gif", "tiff", "heif", "avif")
_HEIF_BRANDS = {b"heic", b"heix", b"hevc", b"hevx", b"heim", b"heis", b"hevm", b"hevs", b"mif1"}
_AVIF_BRANDS = {b"avif", b"avis"}


class DeriveError(Exception):
    """A file that cannot be turned into derivatives. ``code`` is what the UI and the API see."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True)
class Derived:
    format: str
    width: int  # of the original, after orientation
    height: int
    thumb: bytes  # WebP
    thumb_size: tuple[int, int]
    preview: bytes | None  # WebP, None when not requested
    preview_size: tuple[int, int] | None
    phash: int  # unsigned 64-bit dHash
    thumbhash: bytes
    color: bytes  # 3 bytes, mean sRGB colour


def sniff_format(data: bytes) -> str | None:
    """The format named by the magic bytes, or None. Does not parse the file."""
    head = data[:16]
    if head[:3] == b"\xff\xd8\xff":
        return "jpeg"
    if head[:8] == b"\x89PNG\r\n\x1a\n":
        return "png"
    if head[:6] in (b"GIF87a", b"GIF89a"):
        return "gif"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "webp"
    if head[:4] in (b"II*\x00", b"MM\x00*", b"II+\x00", b"MM\x00+"):
        return "tiff"
    if head[4:8] == b"ftyp" and len(data) >= 16:
        size = int.from_bytes(data[:4], "big")
        end = min(len(data), size if 16 <= size <= 4096 else 64)
        brands = {data[8:12]} | {data[i : i + 4] for i in range(16, end - 3, 4)}
        if brands & _AVIF_BRANDS:
            return "avif"
        if brands & _HEIF_BRANDS:
            return "heif"
    return None


def _vips() -> Any:
    import pyvips

    return pyvips


def configure() -> None:
    """One thread, no operation cache: the child handles one image and exits."""
    vips = _vips()
    vips.cache_set_max(0)
    vips.cache_set_max_mem(0)
    vips.concurrency_set(1)


def _to_srgb8(image: Any) -> Any:
    """sRGB, 8 bits, 3 bands (4 with alpha); grey, 16-bit and CMYK inputs are converted."""
    if image.interpretation != "srgb":
        image = image.colourspace("srgb")
    if image.format != "uchar":
        image = image.cast("uchar")
    if image.bands > 4:
        image = image.extract_band(0, n=4 if image.hasalpha() else 3)
    if image.bands == 1:
        image = image.bandjoin([image, image])
    return image


def dhash(image: Any) -> int:
    """64-bit difference hash of an oriented sRGB image: bit set where a pixel is brighter than
    its right neighbour, 8 rows of 8 comparisons, most significant bit first."""
    flat = image.flatten(background=[255, 255, 255]) if image.hasalpha() else image
    small = flat.colourspace("b-w").thumbnail_image(9, height=8, size="force", no_rotate=True)
    pixels = bytes(small.write_to_memory())
    value = 0
    for y in range(8):
        for x in range(8):
            value = (value << 1) | (1 if pixels[y * 9 + x] > pixels[y * 9 + x + 1] else 0)
    return value


def mean_color(image: Any) -> bytes:
    flat = image.flatten(background=[255, 255, 255]) if image.hasalpha() else image
    one = flat.thumbnail_image(1, height=1, size="force", no_rotate=True)
    return bytes(min(255, max(0, round(v))) for v in one.getpoint(0, 0)[:3])


def oriented_size(
    original: tuple[int, int], rendered: tuple[int, int], orientation: int
) -> tuple[int, int]:
    """The original's size after orientation, from its long and short edges and the aspect of
    the rendered image (always upright), so it does not depend on which loader rotated it."""
    long_edge, short_edge = max(original), min(original)
    rw, rh = rendered
    if rw == rh:  # cannot tell from the rendering: trust the orientation tag
        w, h = original
        return (h, w) if orientation >= 5 else (w, h)
    if max(rw, rh) == long_edge:  # not scaled down
        return rw, rh
    return (long_edge, short_edge) if rw > rh else (short_edge, long_edge)


def make_derivatives(data: bytes, *, max_pixels: int, want_preview: bool = True) -> Derived:
    vips = _vips()
    configure()
    fmt = sniff_format(data)
    if fmt is None:
        raise DeriveError("unsupported", "not a JPEG, PNG, WebP, GIF, TIFF, HEIC or AVIF image")
    try:
        header = vips.Image.new_from_buffer(data, "", access="sequential", fail_on="error")
        if header.width <= 0 or header.height <= 0:
            raise DeriveError("corrupt", "the image has no pixels")
        if header.width * header.height > max_pixels:
            raise DeriveError(
                "pixel_limit",
                f"{header.width} x {header.height} pixels is over the {max_pixels} pixel limit",
            )
        orientation = header.get("orientation") if header.get_typeof("orientation") else 1
        original = (header.width, header.height)
        first = PREVIEW_SIZE if want_preview else THUMB_SIZE
        base = vips.Image.thumbnail_buffer(
            data, first, height=first, size="down", export_profile="srgb", fail_on="error"
        )
        base = _to_srgb8(base).copy_memory()  # render once: several consumers follow
        if want_preview:
            thumb_image = _to_srgb8(
                base.thumbnail_image(THUMB_SIZE, height=THUMB_SIZE, size="down", no_rotate=True)
            )
        else:
            thumb_image = base
        small = _to_srgb8(
            thumb_image.thumbnail_image(MAX_SIDE, height=MAX_SIDE, size="down", no_rotate=True)
        )
        rgba = small if small.bands == 4 else small.bandjoin(255)
        placeholder = rgba_to_thumbhash(rgba.width, rgba.height, bytes(rgba.write_to_memory()))
        phash = dhash(thumb_image)
        color = mean_color(thumb_image)
        thumb_bytes = thumb_image.webpsave_buffer(Q=WEBP_QUALITY, strip=True)
        preview_bytes = base.webpsave_buffer(Q=WEBP_QUALITY, strip=True) if want_preview else None
    except vips.Error as exc:
        raise _classify(exc, fmt) from None
    width, height = oriented_size(original, (base.width, base.height), int(orientation))
    return Derived(
        format=fmt,
        width=width,
        height=height,
        thumb=thumb_bytes,
        thumb_size=(thumb_image.width, thumb_image.height),
        preview=preview_bytes,
        preview_size=(base.width, base.height) if want_preview else None,
        phash=phash,
        thumbhash=placeholder,
        color=color,
    )


def _classify(exc: Exception, fmt: str) -> DeriveError:
    message = " ".join(str(exc).split())[:300]
    lowered = message.lower()
    heif = fmt in ("heif", "avif")  # libheif reports a missing codec plugin as "unsupported"
    if heif and ("unsupported" in lowered or "no decoder" in lowered or "plugin" in lowered):
        return DeriveError("unsupported", f"this {fmt} file uses a codec that is not installed")
    return DeriveError("corrupt", message or "the image could not be decoded")


def hamming(a: int, b: int) -> int:
    return (a ^ b).bit_count()


def to_signed64(value: int) -> int:
    """Unsigned 64-bit to the signed bigint Postgres stores (same bits)."""
    return value - (1 << 64) if value >= 1 << 63 else value


def from_signed64(value: int) -> int:
    return value + (1 << 64) if value < 0 else value
