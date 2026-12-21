"""Deep-zoom tile pyramids of one large photo (OP-039). Runs inside the sandboxed decoder child,
like ``derive`` and ``raw``; the server never imports ``pyvips``.

Pipeline (libvips, one thread):

1. Open the image with **sequential access**: libvips then streams it top to bottom and
   ``dzsave`` builds every level of the pyramid on the fly from a strip of rows, so memory stays
   at a few strips plus the encoded tiles (about 90 MB for 24 MP, 145 MB for 60 MP, measured),
   whatever the pixel count. Nothing is written to disk.
2. Turn it upright. Orientation 1 and 2 (a mirror) stream; the others (rotations and flips that
   need the bottom rows first) render the picture into memory once, after it has been converted
   to 8 bits. If that picture would exceed the memory budget the image is halved on load first
   (JPEG shrink-on-load), which drops the top level and keeps the levels below.
3. sRGB, 8 bits: the embedded ICC profile is applied when there is one (as the thumbnail
   pipeline's ``export_profile`` does), 16-bit, grey and CMYK inputs are converted.
4. ``dzsave`` into an in-memory zip with ``depth="onetile"``: 512 px tiles with 1 px overlap,
   WebP, every metadata block stripped (no EXIF, GPS, XMP or ICC profile in a tile).
5. The tiles are read out of the zip in canonical order (``media/pyramid.py``).

The picture that is tiled, recorded as ``source``:

* ``image``: an ordinary image, at full resolution;
* RAW files: the **full-size JPEG the camera rendered**, when the RAW carries one (``embedded``;
  it has the camera's colour, so zooming from the preview into the tiles shows no shift);
  otherwise a **LibRaw development** at full sensor resolution (``demosaic``; at half size when
  the full one would exceed the memory budget); otherwise the largest embedded JPEG if it is
  still above the deep-zoom threshold (``embedded``). Else there is nothing worth tiling:
  ``DeriveError("unsupported")``.

A pyramid with more than ``max_tiles`` tiles is made from the image halved as often as needed:
the levels that remain are the same as the full pyramid's. With the default limits (500 MP,
4096 tiles) this never happens.
"""

import io
import re
import zipfile
from dataclasses import dataclass
from typing import Any

from openphotos.media import derive, raw, rawscan
from openphotos.media.derive import DeriveError
from openphotos.media.pyramid import Pyramid, level_size, scale_exponent

FORMAT = "webp"
QUALITY = 82
EFFORT = 2
# An embedded JPEG at least this share of the RAW's long edge counts as the full-size rendering.
FULL_SIZE_RATIO = 0.9
# LibRaw's working memory per sensor pixel: the raw data (2 bytes), the 4-channel 16-bit image
# (8) and the 8-bit output (3), plus slack.
LIBRAW_BYTES_PER_PIXEL = 16
BYTES_PER_PIXEL = 4  # an upright 8-bit picture held in memory (RGB or RGBA)
_TILE_NAME = re.compile(r"(?:^|/)t_files/(\d+)/(\d+)_(\d+)\.(\w+)$")


@dataclass(frozen=True)
class TileParams:
    tile_size: int = 512
    overlap: int = 1
    format: str = FORMAT
    quality: int = QUALITY
    effort: int = EFFORT
    max_tiles: int = 4096
    min_long_edge: int = 4096  # a RAW's fallback picture must be larger than this
    memory_budget: int = 3 * 1024**3  # bytes for a picture held in memory (rotation, LibRaw)

    @classmethod
    def from_request(cls, data: dict[str, Any]) -> "TileParams":
        defaults = cls()
        return cls(
            tile_size=int(data.get("tile_size", defaults.tile_size)),
            overlap=int(data.get("overlap", defaults.overlap)),
            format=str(data.get("format", defaults.format)),
            quality=int(data.get("quality", defaults.quality)),
            effort=int(data.get("effort", defaults.effort)),
            max_tiles=int(data.get("max_tiles", defaults.max_tiles)),
            min_long_edge=int(data.get("min_long_edge", defaults.min_long_edge)),
            memory_budget=int(data.get("memory_budget", defaults.memory_budget)),
        )

    def to_request(self) -> dict[str, Any]:
        return {
            "tile_size": self.tile_size,
            "overlap": self.overlap,
            "format": self.format,
            "quality": self.quality,
            "effort": self.effort,
            "max_tiles": self.max_tiles,
            "min_long_edge": self.min_long_edge,
            "memory_budget": self.memory_budget,
        }


@dataclass(frozen=True)
class TileSet:
    width: int  # of the tiled picture (the top level)
    height: int
    source: str  # image, embedded or demosaic
    tiles: list[bytes]  # encoded tiles in canonical order (media/pyramid.py)


def _open(source: "bytes | str", **options: Any) -> Any:
    vips = derive._vips()
    if isinstance(source, str):
        return vips.Image.new_from_file(source, **options)
    return vips.Image.new_from_buffer(source, "", **options)


def _srgb8(image: Any, *, icc: bool) -> Any:
    if icc and image.get_typeof("icc-profile-data"):
        image = image.icc_transform("srgb", embedded=True, intent="relative")
    elif image.interpretation != "srgb":
        image = image.colourspace("srgb")
    if image.format in ("ushort", "short"):
        image = image.cast("uchar", shift=True)
    return derive._to_srgb8(image)


def _upright(
    source: "bytes | str",
    fmt: str,
    *,
    max_pixels: int,
    params: TileParams,
    orientation: int | None,
    icc: bool,
) -> Any:
    """The picture to tile, upright, sRGB 8-bit, as a lazy (mostly sequential) libvips image."""
    header = _open(source, access="sequential", fail_on="error")
    if header.width <= 0 or header.height <= 0:
        raise DeriveError("corrupt", "the image has no pixels")
    if header.width * header.height > max_pixels:
        raise DeriveError(
            "pixel_limit",
            f"{header.width} x {header.height} pixels is over the {max_pixels} pixel limit",
        )
    if orientation is None:
        orientation = int(header.get("orientation")) if header.get_typeof("orientation") else 1
    if not 1 <= orientation <= 8:
        orientation = 1
    in_memory = orientation not in (1, 2)
    w, h = (header.height, header.width) if orientation >= 5 else (header.width, header.height)
    k = scale_exponent(w, h, max_tiles=params.max_tiles, tile_size=params.tile_size)
    if in_memory:
        while k < 30:
            sw, sh = level_size(w, h, k)
            if sw * sh * BYTES_PER_PIXEL <= params.memory_budget:
                break
            k += 1
    factor = 1 << k
    image = header
    if factor > 1:
        rest = factor
        if fmt == "jpeg":
            load = min(factor, 8)
            image = _open(source, access="sequential", fail_on="error", shrink=load)
            rest = factor // load
        if rest > 1:
            image = image.shrink(rest, rest)
    image = _srgb8(image, icc=icc)
    if orientation == 2:
        image = image.fliphor()
    elif in_memory:
        image = derive.apply_orientation(image.copy_memory(), orientation)
    return image


def _pyramid(image: Any, params: TileParams) -> list[bytes]:
    """``dzsave`` into memory, then the tiles in canonical order."""
    vips = derive._vips()
    pyramid = Pyramid(image.width, image.height, params.tile_size, params.overlap)
    if pyramid.count > params.max_tiles:  # scale_exponent should have prevented this
        raise DeriveError("pixel_limit", f"{pyramid.count} tiles is over the limit")
    suffix = f".{params.format}[Q={params.quality},effort={params.effort}]"
    options: dict[str, Any] = {
        "imagename": "t",
        "tile_size": params.tile_size,
        "overlap": params.overlap,
        "depth": "onetile",
        "suffix": suffix,
        "skip_blanks": -1,
    }
    try:
        buf = image.dzsave_buffer(**options, keep=0)  # keep=none: no metadata in any tile
    except vips.Error as exc:
        if "keep" not in str(exc):
            raise
        buf = image.dzsave_buffer(**options, strip=True)  # libvips before 8.15
    archive = zipfile.ZipFile(io.BytesIO(buf))
    found: dict[tuple[int, int, int], zipfile.ZipInfo] = {}
    for info in archive.infolist():
        m = _TILE_NAME.search(info.filename)
        if m and m.group(4) == params.format:
            found[(int(m.group(1)), int(m.group(2)), int(m.group(3)))] = info
    if len(found) != pyramid.count:
        raise DeriveError("internal", f"dzsave wrote {len(found)} tiles, expected {pyramid.count}")
    # libvips numbers the levels of a "onetile" pyramid from 0 or with DZI numbers, by version.
    shift = pyramid.max_level - max(lv for lv, _x, _y in found)
    try:
        tiles = [archive.read(found[(lv - shift, x, y)]) for lv, x, y in pyramid.tiles()]
    except KeyError:
        raise DeriveError("internal", "dzsave wrote a different pyramid") from None
    del buf
    return tiles


def _tiles_of(
    source: "bytes | str",
    fmt: str,
    *,
    max_pixels: int,
    params: TileParams,
    orientation: int | None = None,
    label: str = "image",
) -> TileSet:
    vips = derive._vips()
    last: Exception | None = None
    for icc in (True, False):  # a damaged ICC profile: tile without it rather than not at all
        try:
            image = _upright(
                source,
                fmt,
                max_pixels=max_pixels,
                params=params,
                orientation=orientation,
                icc=icc,
            )
            tiles = _pyramid(image, params)
            return TileSet(image.width, image.height, label, tiles)
        except vips.Error as exc:
            last = exc
    raise derive._classify(last or RuntimeError("tiling failed"), fmt) from None


def image_tiles(source: "bytes | str", *, max_pixels: int, params: TileParams) -> TileSet:
    """Tiles of an ordinary image (bytes, or the path of a file in scratch space)."""
    derive.configure()
    fmt = derive.sniff_format(derive.read_head(source, 4096))
    if fmt is None:
        raise DeriveError("unsupported", "not a JPEG, PNG, WebP, GIF, TIFF, HEIC or AVIF image")
    return _tiles_of(source, fmt, max_pixels=max_pixels, params=params)


def embedded_tiles(
    jpeg: bytes, hint: dict[str, Any], *, max_pixels: int, params: TileParams
) -> TileSet:
    """Tiles of a RAW's embedded JPEG, oriented by the RAW's ``hint`` exactly as
    ``raw.embedded_derivatives`` orients the thumbnails."""
    derive.configure()
    vips = derive._vips()
    try:
        header = vips.Image.new_from_buffer(jpeg, "", access="sequential", fail_on="error")
        size = (header.width, header.height)
    except vips.Error as exc:
        raise derive._classify(exc, "jpeg") from None
    raw_size = (
        (int(hint["width"]), int(hint["height"]))
        if hint.get("width") and hint.get("height")
        else None
    )
    orientation = rawscan.choose_orientation(
        size, raw.jpeg_orientation_tag(jpeg), hint.get("orientation"), raw_size
    )
    return _tiles_of(
        jpeg, "jpeg", max_pixels=max_pixels, params=params, orientation=orientation,
        label="embedded",
    )  # fmt: skip


def _develop(lib: Any, *, max_pixels: int, params: TileParams) -> TileSet:
    """A full-resolution LibRaw development (half size when the full one would not fit)."""
    rawpy = raw._rawpy()
    sizes = lib.sizes
    pixels = sizes.raw_width * sizes.raw_height
    if pixels > max_pixels:
        raise DeriveError(
            "pixel_limit",
            f"{sizes.raw_width} x {sizes.raw_height} pixels is over the {max_pixels} pixel limit",
        )
    half = pixels * LIBRAW_BYTES_PER_PIXEL > params.memory_budget
    try:
        rgb = lib.postprocess(
            use_camera_wb=True,
            output_bps=8,
            half_size=half,
            no_auto_bright=False,
            output_color=rawpy.ColorSpace.sRGB,
        )
    except MemoryError:
        raise DeriveError("memory", "out of memory developing the RAW file") from None
    except rawpy.LibRawError as exc:
        raise raw._classify_libraw(exc) from None
    vips = derive._vips()
    h, w, bands = rgb.shape
    image = vips.Image.new_from_memory(rgb.data, w, h, bands, "uchar").copy(interpretation="srgb")
    k = scale_exponent(w, h, max_tiles=params.max_tiles, tile_size=params.tile_size)
    if k:
        image = image.shrink(1 << k, 1 << k)
    try:
        tiles = _pyramid(image, params)
    except vips.Error as exc:
        raise derive._classify(exc, "raw") from None
    return TileSet(image.width, image.height, "demosaic", tiles)


def raw_tiles(source: "bytes | str", *, max_pixels: int, params: TileParams) -> TileSet:
    """Tiles of a whole RAW file (bytes, or a path in scratch space); see the module docstring
    for which picture is used."""
    head = derive.read_head(source, 64)
    kind = rawscan.sniff_raw(head)
    if kind is None:
        if derive.sniff_format(head) not in (None, "tiff"):  # a JPEG or HEIC named .cr2
            return image_tiles(source, max_pixels=max_pixels, params=params)
        raise DeriveError("unsupported", "not a RAW file this decoder knows")
    derive.configure()
    with raw._mapped(source) as view:
        src = rawscan.BytesSource(view)
        scan = rawscan.scan_raw(src, kind) or rawscan.RawScan(kind)
        hint: dict[str, Any] = rawscan.hint_of(scan)
        best = scan.best()
        jpeg = src.read(best.offset, best.length) if best is not None else None
        try:
            lib = raw._open(source)
        except Exception as exc:  # noqa: BLE001 - every LibRaw error class
            lib, failure = None, raw._classify_libraw(exc)
        else:
            failure = None
        try:
            raw_long = max(hint["width"] or 0, hint["height"] or 0)
            if lib is not None:
                raw_long = raw_long or max(lib.sizes.width, lib.sizes.height)
            if best is not None and jpeg and best.long_edge >= FULL_SIZE_RATIO * raw_long > 0:
                try:
                    return embedded_tiles(jpeg, hint, max_pixels=max_pixels, params=params)
                except DeriveError:
                    pass  # damaged: develop the sensor data instead
            if lib is not None:
                try:
                    return _develop(lib, max_pixels=max_pixels, params=params)
                except DeriveError as exc:
                    failure = exc
        finally:
            if lib is not None:
                lib.close()
        if best is not None and jpeg and best.long_edge > params.min_long_edge:
            return embedded_tiles(jpeg, hint, max_pixels=max_pixels, params=params)
    if failure is not None and failure.code not in ("unsupported", "corrupt"):
        raise failure
    raise DeriveError("unsupported", "no full-resolution picture in this RAW file to tile")
