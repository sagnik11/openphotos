"""RAW files to derivatives (OP-027). Runs inside the sandboxed decoder child, like ``derive``.

Which pixels become the thumbnail and the preview, in order:

1. **The embedded JPEG** the camera rendered, when there is one whose long edge is at least
   ``EMBEDDED_MIN`` (1600 px). Found by ``rawscan`` (TIFF IFDs, RAF header, CR3 boxes), or, for
   makers it does not know, by LibRaw's thumbnail extractor. ``source`` is ``embedded``.
2. **A LibRaw development** (``rawpy``) with the camera's white balance, AHD demosaicing, sRGB
   output, 8 bits. Files of 4096 px or more on the long edge are developed at half size (each 2x2
   block of the sensor becomes one pixel: no interpolation, a quarter of the memory and time),
   which still leaves 2048 px or more for the preview. ``source`` is ``demosaic``.
3. **A smaller embedded JPEG**, when LibRaw cannot develop the file (a camera newer than the
   LibRaw in the image, a damaged sensor block): a 640 px picture beats a placeholder.
   ``source`` is ``embedded``.

If none works the file is undecodable: ``DeriveError`` with ``unsupported`` (LibRaw does not know
the format or camera) or ``corrupt`` / ``pixel_limit`` / ``memory``.

Orientation comes from the RAW (its EXIF), never from guesswork alone: see
``rawscan.choose_orientation`` for how the embedded JPEG's own tag, its shape and the RAW's tag are
reconciled. A LibRaw development is rotated by LibRaw from the RAW's flip.
"""

import io
import mmap
from contextlib import contextmanager
from typing import Any

from openphotos.media import derive, images, rawscan, tiff
from openphotos.media.derive import Derived, DeriveError

EMBEDDED_MIN = 1600  # long edge, px: below this the preview would be upscaled on a retina screen
HALF_SIZE_FROM = 2 * derive.PREVIEW_SIZE
ASPECT_TOLERANCE = 0.02

_FLIP_TO_EXIF = {0: 1, 3: 3, 5: 8, 6: 6}


def jpeg_orientation_tag(jpeg: bytes) -> int | None:
    """The EXIF Orientation the JPEG itself carries, or None when it has no EXIF orientation
    (libvips reports 1 for both "absent" and "upright", which the RAW logic must tell apart)."""
    parts = images.parse_jpeg(jpeg[: 256 * 1024])
    if not parts.exif:
        return None
    value = tiff.parse_tiff(parts.exif).get("IFD0", {}).get("Orientation")
    return value if isinstance(value, int) and 1 <= value <= 8 else None


def embedded_derivatives(
    jpeg: bytes, hint: dict[str, Any], *, max_pixels: int, want_preview: bool
) -> Derived:
    """Derivatives of an embedded JPEG, oriented by the RAW's ``hint`` (``orientation``,
    ``width`` and ``height`` of the RAW as stored, each possibly None). Recorded size: the
    RAW's own (oriented) when its shape matches the JPEG's, else the JPEG's."""
    vips = derive._vips()
    try:
        header = vips.Image.new_from_buffer(jpeg, "", access="sequential", fail_on="error")
        size = (header.width, header.height)
    except vips.Error as exc:
        raise derive._classify(exc, "jpeg") from None
    tag = jpeg_orientation_tag(jpeg)
    raw_orientation = hint.get("orientation")
    raw_size = (
        (int(hint["width"]), int(hint["height"]))
        if hint.get("width") and hint.get("height")
        else None
    )
    orientation = rawscan.choose_orientation(size, tag, raw_orientation, raw_size)
    recorded = None
    if raw_size is not None:
        rw, rh = raw_size
        if (raw_orientation or 1) >= 5:
            rw, rh = rh, rw
        jw, jh = size if orientation < 5 else (size[1], size[0])
        if abs(rw / rh - jw / jh) <= ASPECT_TOLERANCE * (jw / jh):
            recorded = (rw, rh)
    return derive.make_derivatives(
        jpeg,
        max_pixels=max_pixels,
        want_preview=want_preview,
        orientation=orientation,
        source="embedded",
        size=recorded,
    )


@contextmanager
def _mapped(source: "bytes | str") -> Any:
    """A sliceable view of the file: the bytes themselves, or a read-only ``mmap`` of the path."""
    if isinstance(source, bytes):
        yield source
        return
    with open(source, "rb") as f:
        size = f.seek(0, 2)
        if size == 0:
            yield b""
            return
        with mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as view:
            yield view


def _rawpy() -> Any:
    import rawpy

    return rawpy


def _classify_libraw(exc: Exception) -> DeriveError:
    rawpy = _rawpy()

    message = " ".join(str(exc).split())[:300] or type(exc).__name__
    if isinstance(exc, (rawpy.LibRawFileUnsupportedError, rawpy.LibRawNotImplementedError)):
        return DeriveError("unsupported", f"LibRaw does not support this file: {message}")
    if isinstance(exc, (rawpy.LibRawUnsufficientMemoryError, rawpy.LibRawMemPoolOverflowError)):
        return DeriveError("memory", "LibRaw ran out of memory")
    if isinstance(exc, rawpy.NotSupportedError):
        return DeriveError("unsupported", message)
    return DeriveError("corrupt", f"LibRaw could not read the file: {message}")


def _open(source: "bytes | str") -> Any:
    rawpy = _rawpy()

    return rawpy.imread(io.BytesIO(source) if isinstance(source, bytes) else source)


def _libraw_thumb(raw: Any) -> tuple[bytes, rawscan.BytesSource] | None:
    """LibRaw's own thumbnail when it is a JPEG (some makers hide theirs in a MakerNote)."""
    rawpy = _rawpy()

    try:
        thumb = raw.extract_thumb()
    except rawpy.LibRawError:
        return None
    if thumb.format != rawpy.ThumbFormat.JPEG:
        return None
    data = bytes(thumb.data)
    return data, rawscan.BytesSource(data)


def _develop(raw: Any, *, max_pixels: int, want_preview: bool) -> Derived:
    rawpy = _rawpy()

    sizes = raw.sizes
    if sizes.raw_width * sizes.raw_height > max_pixels:
        raise DeriveError(
            "pixel_limit",
            f"{sizes.raw_width} x {sizes.raw_height} pixels is over the {max_pixels} pixel limit",
        )
    width, height = sizes.width, sizes.height
    if sizes.flip in (5, 6):
        width, height = height, width
    half = max(width, height) >= HALF_SIZE_FROM
    try:
        rgb = raw.postprocess(
            use_camera_wb=True,
            output_bps=8,
            half_size=half,
            no_auto_bright=False,
            output_color=rawpy.ColorSpace.sRGB,
        )
    except MemoryError:
        raise DeriveError("memory", "out of memory developing the RAW file") from None
    except rawpy.LibRawError as exc:
        raise _classify_libraw(exc) from None
    vips = derive._vips()
    derive.configure()
    h, w, bands = rgb.shape
    image = vips.Image.new_from_memory(rgb.data, w, h, bands, "uchar")
    return derive.derive_from_image(
        image,
        want_preview=want_preview,
        fmt="raw",
        width=width,
        height=height,
        source="demosaic",
    )


def make_raw_derivatives(source: "bytes | str", *, max_pixels: int, want_preview: bool) -> Derived:
    """``source`` is the RAW file's bytes or the path of a file holding it."""
    head = derive.read_head(source, 64)
    kind = rawscan.sniff_raw(head)
    if kind is None:
        if derive.sniff_format(head) not in (None, "tiff"):  # a JPEG or HEIC named .cr2
            return derive.make_derivatives(source, max_pixels=max_pixels, want_preview=want_preview)
        raise DeriveError("unsupported", "not a RAW file this decoder knows")
    derive.configure()
    with _mapped(source) as view:
        src = rawscan.BytesSource(view)
        scan = rawscan.scan_raw(src, kind) or rawscan.RawScan(kind)
        hint: dict[str, Any] = rawscan.hint_of(scan)
        best = scan.best()
        best_jpeg: bytes | None = None
        if best is not None:
            best_jpeg = src.read(best.offset, best.length)
            if best.long_edge >= EMBEDDED_MIN:
                try:
                    return embedded_derivatives(
                        best_jpeg, hint, max_pixels=max_pixels, want_preview=want_preview
                    )
                except DeriveError:
                    pass  # a damaged preview: develop the sensor data instead

        failure: DeriveError | None = None
        try:
            raw = _open(source)
        except Exception as exc:  # noqa: BLE001 - every LibRaw error class
            failure = _classify_libraw(exc)
            raw = None
        if raw is not None:
            with raw:
                flip = _FLIP_TO_EXIF.get(int(raw.sizes.flip), 1)
                libraw_hint = {
                    "orientation": hint["orientation"] or flip,
                    "width": hint["width"] or raw.sizes.width,
                    "height": hint["height"] or raw.sizes.height,
                }
                thumb = (
                    _libraw_thumb(raw) if best is None or best.long_edge < EMBEDDED_MIN else None
                )
                if thumb is not None:
                    jpeg, jsrc = thumb
                    size = rawscan.jpeg_size(jsrc, 0, len(jpeg))
                    if size is not None and max(size) >= EMBEDDED_MIN:
                        try:
                            return embedded_derivatives(
                                jpeg,
                                libraw_hint,
                                max_pixels=max_pixels,
                                want_preview=want_preview,
                            )
                        except DeriveError:
                            pass
                try:
                    return _develop(raw, max_pixels=max_pixels, want_preview=want_preview)
                except DeriveError as exc:
                    failure = exc
                if failure.code in ("pixel_limit", "memory"):
                    raise failure
                # Developing failed: a small embedded picture is better than none.
                if best_jpeg is None and thumb is not None:
                    best_jpeg = thumb[0]
                    hint = libraw_hint
        if best_jpeg is not None:
            try:
                return embedded_derivatives(
                    best_jpeg, hint, max_pixels=max_pixels, want_preview=want_preview
                )
            except DeriveError:
                pass
        raise failure or DeriveError("unsupported", "no usable preview and no decoder")
