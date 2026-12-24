"""The bare pixels of a picture, for the models that look at it (``openphotos.ml``).

Runs in the decoder child (``openphotos.media.sandbox.pixels``), which imports libvips.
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
