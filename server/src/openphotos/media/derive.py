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
   files. Without a preview the decoder shrinks only as far as the largest thumbnail needs.
   The thumbnails are made from that image: ``thumb256`` (256 px long edge, kept for clients that
   predate the sized set) and the sized set of ``media/sizes.py``, ``thumb_s`` and ``thumb_m``
   (short edge 200 and 400 px, long edge capped at 3x, for ``srcset``).
4. Encode all of them as WebP (the preview at quality 80, the sized thumbnails at the quality of
   their spec) with every metadata block stripped: no EXIF, GPS, XMP or ICC profile (the pixels
   are already sRGB).
5. From the oriented thumbnail: a 64-bit dHash (9 x 8 grey), the mean colour and a ThumbHash.
"""

from dataclasses import dataclass
from typing import Any

from openphotos.media.sizes import (
    THUMB_SPECS,
    WEBP_EFFORT,
    ThumbSpec,
    longest_edge_needed,
    thumb_dimensions,
)
from openphotos.media.thumbhash import MAX_SIDE, rgba_to_thumbhash

THUMB_SIZE = 256
PREVIEW_SIZE = 2048
WEBP_QUALITY = 80
# Bump when the output of the pipeline changes (sizes, quality, hash algorithm) and call
# ``openphotos.jobs.rerun_stale(stage="thumb")``: the version is the ``thumb`` handler's version.
DERIVE_VERSION = (
    f"3:t{THUMB_SIZE}:{','.join(spec.tag for spec in THUMB_SPECS)}:p{PREVIEW_SIZE}:q{WEBP_QUALITY}"
)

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
class SizedThumb:
    """One file of the sized thumbnail set (``media/sizes.py``)."""

    name: str  # thumb_s or thumb_m
    data: bytes  # WebP
    size: tuple[int, int]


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
    source: str = "image"  # image (ordinary decoder), embedded (RAW's JPEG) or demosaic (LibRaw)
    sized: tuple[SizedThumb, ...] = ()  # thumb_s and thumb_m, WebP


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


def apply_orientation(image: Any, orientation: int) -> Any:
    """``image`` turned upright as EXIF ``orientation`` (1 to 8) says; 1 returns it unchanged."""
    if orientation in (None, 1):
        return image
    vips = _vips()
    tagged = image.copy()
    tagged.set_type(vips.GValue.gint_type, "orientation", int(orientation))
    return tagged.autorot()


def derive_from_image(
    image: Any,
    *,
    want_preview: bool,
    fmt: str,
    width: int,
    height: int,
    source: str = "image",
) -> Derived:
    """Derivatives of an upright image (any size, any colour space). ``width`` and ``height``
    are what is recorded as the original's size."""
    vips = _vips()
    first = _base_edge(image.width, image.height, want_preview)
    try:
        base = _to_srgb8(
            image.thumbnail_image(first, height=first, size="down", no_rotate=True)
        ).copy_memory()
        out = _outputs(base, want_preview, (width, height))
    except vips.Error as exc:
        raise _classify(exc, fmt) from None
    return Derived(
        format=fmt,
        width=width,
        height=height,
        thumb=out.thumb,
        thumb_size=(out.thumb_image.width, out.thumb_image.height),
        preview=out.preview,
        preview_size=(base.width, base.height) if want_preview else None,
        phash=out.phash,
        thumbhash=out.placeholder,
        color=out.color,
        source=source,
        sized=out.sized,
    )


def _base_edge(width: int, height: int, want_preview: bool) -> int:
    """Long edge of the picture the outputs are made from: the preview size, or just what the
    largest thumbnail needs (the decoder shrinks on load, so this is what the work costs)."""
    if want_preview:
        return PREVIEW_SIZE
    return max(THUMB_SIZE, longest_edge_needed(width, height))


@dataclass(frozen=True)
class _Outputs:
    thumb_image: Any
    thumb: bytes
    preview: bytes | None
    placeholder: bytes
    phash: int
    color: bytes
    sized: tuple[SizedThumb, ...]


def _sized_thumbs(base: Any, size: tuple[int, int]) -> tuple[SizedThumb, ...]:
    """The sized set from the upright ``base``. ``size`` is the original's size after orientation
    (what ``assets.width`` and ``assets.height`` will say), so the dimensions match what
    ``thumb_dimensions`` tells a client; a ``base`` that is smaller than that (a RAW's small
    embedded preview) gives smaller files instead of enlarged ones."""
    out = []
    for spec in THUMB_SPECS:
        tw, th = thumb_dimensions(size[0], size[1], spec)
        if tw > base.width or th > base.height:
            tw, th = thumb_dimensions(base.width, base.height, spec)
        image = _to_srgb8(
            base
            if (tw, th) == (base.width, base.height)
            else base.thumbnail_image(tw, height=th, size="force", no_rotate=True)
        )
        out.append(SizedThumb(spec.name, _webp(image, spec), (image.width, image.height)))
    return tuple(out)


def _webp(image: Any, spec: ThumbSpec) -> bytes:
    return image.webpsave_buffer(Q=spec.quality, effort=WEBP_EFFORT, strip=True)


def _outputs(base: Any, want_preview: bool, size: tuple[int, int]) -> _Outputs:
    """Thumbnails, WebP files, ThumbHash, dHash and mean colour of the upright ``base``."""
    thumb_image = _to_srgb8(
        base.thumbnail_image(THUMB_SIZE, height=THUMB_SIZE, size="down", no_rotate=True)
    )
    small = _to_srgb8(
        thumb_image.thumbnail_image(MAX_SIDE, height=MAX_SIDE, size="down", no_rotate=True)
    )
    rgba = small if small.bands == 4 else small.bandjoin(255)
    placeholder = rgba_to_thumbhash(rgba.width, rgba.height, bytes(rgba.write_to_memory()))
    return _Outputs(
        thumb_image=thumb_image,
        thumb=thumb_image.webpsave_buffer(Q=WEBP_QUALITY, strip=True),
        preview=base.webpsave_buffer(Q=WEBP_QUALITY, strip=True) if want_preview else None,
        placeholder=placeholder,
        phash=dhash(thumb_image),
        color=mean_color(thumb_image),
        sized=_sized_thumbs(base, size),
    )


def read_head(source: "bytes | str", n: int = 64) -> bytes:
    if isinstance(source, str):
        with open(source, "rb") as f:
            return f.read(n)
    return source[:n]


def make_derivatives(
    data: "bytes | str",
    *,
    max_pixels: int,
    want_preview: bool = True,
    orientation: int | None = None,
    source: str = "image",
    size: tuple[int, int] | None = None,
) -> Derived:
    """Derivatives of an encoded image. ``data`` is its bytes, or the path of a file holding them
    (large originals: read sequentially with shrink-on-load, never loaded whole).

    ``orientation`` (1 to 8) replaces the file's own EXIF orientation; ``size`` replaces the
    recorded (oriented) size, which is otherwise the image's own; ``source`` is stored on the
    result (RAW previews pass ``embedded``)."""
    vips = _vips()
    configure()
    fmt = sniff_format(read_head(data, 4096))
    if fmt is None:
        raise DeriveError("unsupported", "not a JPEG, PNG, WebP, GIF, TIFF, HEIC or AVIF image")
    try:
        if isinstance(data, str):
            header = vips.Image.new_from_file(data, access="sequential", fail_on="error")
        else:
            header = vips.Image.new_from_buffer(data, "", access="sequential", fail_on="error")
        if header.width <= 0 or header.height <= 0:
            raise DeriveError("corrupt", "the image has no pixels")
        if header.width * header.height > max_pixels:
            raise DeriveError(
                "pixel_limit",
                f"{header.width} x {header.height} pixels is over the {max_pixels} pixel limit",
            )
        file_orientation = header.get("orientation") if header.get_typeof("orientation") else 1
        original = (header.width, header.height)
        first = _base_edge(header.width, header.height, want_preview)
        override = orientation is not None
        options: dict[str, Any] = {
            "height": first,
            "size": "down",
            "export_profile": "srgb",
            "fail_on": "error",
            "no_rotate": override,
        }
        if isinstance(data, str):
            base = vips.Image.thumbnail(data, first, **options)
        else:
            base = vips.Image.thumbnail_buffer(data, first, **options)
        if override:
            base = apply_orientation(base, int(orientation or 1))
        base = _to_srgb8(base).copy_memory()  # render once: several consumers follow
        applied = int(orientation) if override else int(file_orientation)
        width, height = size or oriented_size(original, (base.width, base.height), applied)
        out = _outputs(base, want_preview, (width, height))
    except vips.Error as exc:
        raise _classify(exc, fmt) from None
    return Derived(
        format=fmt,
        width=width,
        height=height,
        thumb=out.thumb,
        thumb_size=(out.thumb_image.width, out.thumb_image.height),
        preview=out.preview,
        preview_size=(base.width, base.height) if want_preview else None,
        phash=out.phash,
        thumbhash=out.placeholder,
        color=out.color,
        source=source,
        sized=out.sized,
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
