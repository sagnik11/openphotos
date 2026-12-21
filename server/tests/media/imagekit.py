"""Generated image fixtures for the thumbnail tests (no binary files in the repository).

Everything is made with libvips itself from pixel arrays defined here, so the expected output is
known from first principles: the EXIF orientation table below is the specification's
(0th row and 0th column of the stored image, in display terms), independent of libvips' autorot.
"""

import os
import random
import struct
from collections.abc import Callable

import pytest
import pyvips

RED = (230, 30, 30)
GREEN = (30, 200, 30)
BLUE = (30, 30, 230)
YELLOW = (240, 220, 20)
# Upright picture, 48 x 32: red top-left, green top-right, blue bottom-left, yellow bottom-right.
DISPLAY_W, DISPLAY_H = 48, 32


def upright(x: int, y: int) -> tuple[int, int, int]:
    left, top = x < DISPLAY_W // 2, y < DISPLAY_H // 2
    return {(True, True): RED, (False, True): GREEN, (True, False): BLUE}.get((left, top), YELLOW)


def _display_xy(o: int, r: int, c: int, w: int, h: int) -> tuple[int, int]:
    """Where stored pixel (row r, column c) of a w x h stored image shows up, per EXIF
    orientation ``o``."""
    return {
        1: (c, r),
        2: (w - 1 - c, r),
        3: (w - 1 - c, h - 1 - r),
        4: (c, h - 1 - r),
        5: (r, c),
        6: (h - 1 - r, c),
        7: (h - 1 - r, w - 1 - c),
        8: (r, w - 1 - c),
    }[o]


def stored_image(o: int) -> pyvips.Image:
    """The pixels a camera stores so that orientation ``o`` displays ``upright``."""
    w, h = (DISPLAY_W, DISPLAY_H) if o <= 4 else (DISPLAY_H, DISPLAY_W)
    data = bytearray()
    for r in range(h):
        for c in range(w):
            data += bytes(upright(*_display_xy(o, r, c, w, h)))
    return pyvips.Image.new_from_memory(bytes(data), w, h, 3, "uchar").copy(interpretation="srgb")


def with_orientation(image: pyvips.Image, o: int) -> pyvips.Image:
    image = image.copy()
    image.set_type(pyvips.GValue.gint_type, "orientation", o)
    return image


def oriented_jpeg(o: int, *, quality: int = 95) -> bytes:
    return with_orientation(stored_image(o), o).jpegsave_buffer(Q=quality)


def quadrant_colors(image: pyvips.Image) -> dict[str, tuple[int, ...]]:
    """The colour at the centre of each quadrant of an upright rendering."""
    w, h = image.width, image.height
    spots = {"tl": (w // 4, h // 4), "tr": (3 * w // 4, h // 4)}
    spots |= {"bl": (w // 4, 3 * h // 4), "br": (3 * w // 4, 3 * h // 4)}
    return {name: tuple(int(v) for v in image.getpoint(x, y)[:3]) for name, (x, y) in spots.items()}


def close(a: tuple[int, ...], b: tuple[int, ...], tol: int = 40) -> bool:
    return all(abs(x - y) <= tol for x, y in zip(a, b, strict=True))


def noise_picture(seed: int, width: int = 640, height: int = 480) -> pyvips.Image:
    """A smooth, photo-like random picture: 12 x 9 random colour blocks, blurred up."""
    rng = random.Random(seed)
    cells = bytes(rng.randrange(256) for _ in range(12 * 9 * 3))
    small = pyvips.Image.new_from_memory(cells, 12, 9, 3, "uchar").copy(interpretation="srgb")
    return small.resize(width / 12, vscale=height / 9, kernel="cubic")


def photo_like(seed: int, width: int, height: int) -> pyvips.Image:
    """Picture with natural-image statistics for size budgets: noise at several scales (about
    1/f), a sky-like gradient, hard-edged discs and sensor grain. ``noise_picture`` is far too
    smooth to say anything about file sizes."""
    rng = random.Random(seed)
    base = max(width, height)
    layers = None
    for octave in range(7):  # cell sizes base/8 ... base/512: coarse to fine, amplitude 1/f
        cell = max(base // (8 * 2**octave), 2)
        cw, ch = max(width // cell, 2), max(height // cell, 2)
        noise = pyvips.Image.gaussnoise(cw, ch, mean=0.0, sigma=1.0, seed=rng.randrange(1 << 30))
        noise = noise.resize(width / cw, vscale=height / ch, kernel="cubic")
        layers = noise if layers is None else layers + noise
    assert layers is not None
    layers = layers.crop(0, 0, width, height) * (30.0 / layers.deviate())
    ramp = pyvips.Image.xyz(width, height)[1] * (-60.0 / height) + 150.0
    img = (ramp + layers).bandjoin([ramp * 0.9 + layers * 0.8 + 10, ramp * 0.7 + layers * 0.6 + 40])
    xy = pyvips.Image.xyz(width, height)
    for _ in range(12):
        r = rng.randrange(base // 14, base // 4)
        cx, cy = rng.randrange(width), rng.randrange(height)
        mask = ((xy[0] - cx) ** 2 + (xy[1] - cy) ** 2) < r * r
        color = [rng.randrange(40, 230) * 0.5 for _ in range(3)]
        img = mask.ifthenelse(img * 0.5 + color, img)
    grain = pyvips.Image.gaussnoise(width, height, mean=0.0, sigma=5.0, seed=rng.randrange(1 << 30))
    return (img + grain).cast("uchar").copy(interpretation="srgb")


def gradient(width: int = 90, height: int = 60, *, reverse: bool = False) -> pyvips.Image:
    ramp = pyvips.Image.xyz(width, height)[0] * (255.0 / (width - 1))
    if reverse:
        ramp = 255 - ramp
    grey = ramp.cast("uchar")
    return grey.bandjoin(grey).bandjoin(grey).copy(interpretation="srgb")


def jpeg_with_app1(jpeg: bytes, exif_tiff: bytes) -> bytes:
    """Insert an EXIF APP1 segment right after SOI."""
    body = b"Exif\x00\x00" + exif_tiff
    return jpeg[:2] + b"\xff\xe1" + struct.pack(">H", len(body) + 2) + body + jpeg[2:]


def webp_chunks(data: bytes) -> list[bytes]:
    """FourCCs of the top-level chunks of a RIFF/WebP file."""
    assert data[:4] == b"RIFF" and data[8:12] == b"WEBP"
    pos, kinds = 12, []
    while pos + 8 <= len(data):
        kinds.append(data[pos : pos + 4])
        (size,) = struct.unpack_from("<I", data, pos + 4)
        pos += 8 + size + (size & 1)
    return kinds


def can_encode(saver: Callable[[], bytes]) -> bool:
    try:
        saver()
    except pyvips.Error:
        return False
    return True


def require_or_skip(env: str, reason: str) -> None:
    """Skip locally; fail where CI says the codec must exist (``env`` set to 1)."""
    if os.environ.get(env):
        pytest.fail(f"{env} is set but: {reason}")
    pytest.skip(reason)


def heic_fixture(image: pyvips.Image) -> bytes | None:
    """HEVC-coded HEIC, or None when this libheif has no HEVC encoder (decoding is what the
    server needs; the encoder is only used here, to make a fixture)."""
    try:
        return image.heifsave_buffer(compression="hevc", Q=70)
    except pyvips.Error:
        return None


def avif_fixture(image: pyvips.Image) -> bytes | None:
    try:
        return image.heifsave_buffer(compression="av1", Q=70)
    except pyvips.Error:
        return None


def bomb_png(width: int, height: int) -> bytes:
    """A valid PNG header for a huge image with a tiny, truncated body: what a decompression
    bomb looks like before anything is decoded."""
    import zlib

    def chunk(kind: bytes, body: bytes) -> bytes:
        crc = zlib.crc32(kind + body) & 0xFFFFFFFF
        return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    idat = zlib.compress(b"\x00" * 1024, 9)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", idat) + chunk(b"IEND", b"")
