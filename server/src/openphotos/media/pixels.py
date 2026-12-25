"""The bare pixels of a picture, for the models that look at it (``openphotos.ml``), small
pictures made of pixels, and pictures that must not be larger than so many bytes.

Runs in the decoder child (``openphotos.media.sandbox.pixels``, ``.webps`` and ``.fitted``), which
imports libvips.
"""

from typing import Any

from openphotos.media.derive import (
    DeriveError,
    _classify,  # pyright: ignore[reportPrivateUsage]
    _to_srgb8,  # pyright: ignore[reportPrivateUsage]
    _vips,  # pyright: ignore[reportPrivateUsage]
    configure,
    read_head,
    sniff_format,
)

MAX_SIDE = 2048  # 12 MB of pixels


def pixels(
    data: "bytes | str", *, width: int, height: int, squash: bool, max_pixels: int
) -> tuple[int, int, bytes]:
    """Width, height and RGB rows, upright, 8 bits a colour. ``squash``: exactly that size,
    whatever the shape was. Otherwise it is made to fit inside, never larger than it is."""
    if not (0 < width <= MAX_SIDE and 0 < height <= MAX_SIDE):
        raise DeriveError("unsupported", "a size out of range")
    vips = _vips()
    configure()
    fmt = sniff_format(read_head(data, 4096))
    if fmt is None:
        raise DeriveError("unsupported", "not an image of a type this server opens")
    options: dict[str, Any] = {
        "height": height,
        "size": "force" if squash else "down",
        "export_profile": "srgb",
        "fail_on": "error",
    }
    try:
        if isinstance(data, str):
            header = vips.Image.new_from_file(data, access="sequential", fail_on="error")
        else:
            header = vips.Image.new_from_buffer(data, "", access="sequential", fail_on="error")
        if header.width * header.height > max_pixels:
            raise DeriveError("pixel_limit", f"over the {max_pixels} pixel limit")
        if isinstance(data, str):
            image = vips.Image.thumbnail(data, width, **options)
        else:
            image = vips.Image.thumbnail_buffer(data, width, **options)
        image = _to_srgb8(image)
        if image.hasalpha():
            image = image.flatten(background=[255, 255, 255])  # as in ``derive``
        return image.width, image.height, image.write_to_memory()
    except vips.Error as exc:
        raise _classify(exc, fmt) from None


WEBP_QUALITY = 80
MIN_FIT_BYTES = 4096
MIN_FIT_SIDE = 64


def webps(rgb: bytes, *, width: int, height: int, count: int) -> list[bytes]:
    """``count`` pictures of the same size, one after the other in ``rgb``, each as a WebP."""
    size = width * height * 3
    if not (0 < width <= MAX_SIDE and 0 < height <= MAX_SIDE) or len(rgb) != size * count:
        raise DeriveError("unsupported", "pixels that do not fit the size")
    vips = _vips()
    configure()
    out: list[bytes] = []
    try:
        for start in range(0, len(rgb), size):
            image = vips.Image.new_from_memory(rgb[start : start + size], width, height, 3, "uchar")
            image = image.copy(interpretation="srgb")
            out.append(image.webpsave_buffer(Q=WEBP_QUALITY, strip=True))
    except vips.Error as exc:
        raise DeriveError("internal", f"webp: {exc}"[:300]) from None
    return out


FIT_QUALITIES = (82, 70, 58, 46)


def fitted(data: bytes, *, side: int, max_bytes: int, max_pixels: int) -> tuple[int, int, bytes]:
    """Width, height and the picture as a WebP of at most ``max_bytes``, upright, its longer side at
    most ``side``. First the quality goes down, then the size. Nothing but the pixels is kept."""
    if max_bytes < MIN_FIT_BYTES:
        raise DeriveError("unsupported", "a size out of range")
    vips = _vips()
    while side >= MIN_FIT_SIDE:
        width, height, rgb = pixels(
            data, width=side, height=side, squash=False, max_pixels=max_pixels
        )
        image = vips.Image.new_from_memory(rgb, width, height, 3, "uchar")
        image = image.copy(interpretation="srgb")
        try:
            for quality in FIT_QUALITIES:
                encoded = image.webpsave_buffer(Q=quality, strip=True)
                if len(encoded) <= max_bytes:
                    return width, height, encoded
        except vips.Error as exc:
            raise DeriveError("internal", f"webp: {exc}"[:300]) from None
        side = min(side, max(width, height)) * 3 // 4
    raise DeriveError("unsupported", "the picture does not get small enough")
