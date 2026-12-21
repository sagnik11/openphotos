"""Deep-zoom pyramid geometry and the tile pack index (OP-039). Pure: no pyvips, no I/O.

Used on both sides of the sandbox: the decoder child (``media/tiles.py``) emits tiles in the order
defined here, the ``tiles`` job checks the count, and the API maps ``/tiles/{level}/{x}_{y}`` to a
byte range of the pack with it.

Geometry is Deep Zoom (DZI), as libvips ``dzsave`` writes it with ``depth="onetile"``:

* level ``max_level = ceil(log2(max(width, height)))`` is the full image; each level below halves
  both sides, rounding up (``ceil(width / 2^(max_level - level))``);
* only the levels from the first one that fits in a single tile (``min_level``) up to
  ``max_level`` are stored: smaller ones are what the 2048 px preview and the thumbnails are for;
* a level is cut into ``tile_size`` squares; each tile also carries ``overlap`` pixels of its
  neighbours on every side that has one, so a tile is at most ``tile_size + 2 * overlap`` wide.

The pack is every tile's encoded bytes, concatenated in canonical order: levels ascending, then
rows top to bottom, then columns left to right. The index is ``count + 1`` unsigned 32-bit
big-endian offsets into the pack plaintext (the last one is its length), so tile ``i`` is
``pack[offsets[i]:offsets[i + 1]]``.
"""

import math
import struct
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from functools import cached_property

TILE_SIZE = 512
OVERLAP = 1
MAX_PACK_BYTES = (1 << 32) - 1  # u32 offsets
_U32 = struct.Struct(">I")


@dataclass(frozen=True, slots=True)
class Level:
    level: int  # DZI level number
    width: int
    height: int
    columns: int
    rows: int

    @property
    def tiles(self) -> int:
        return self.columns * self.rows


@dataclass(frozen=True)
class Pyramid:
    width: int
    height: int
    tile_size: int = TILE_SIZE
    overlap: int = OVERLAP

    def __post_init__(self) -> None:
        if self.width < 1 or self.height < 1:
            raise ValueError("an image has at least one pixel on each side")
        if self.tile_size < 16 or not 0 <= self.overlap < self.tile_size // 2:
            raise ValueError("bad tile size or overlap")

    @cached_property
    def max_level(self) -> int:
        return max_level_of(self.width, self.height)

    @cached_property
    def levels(self) -> tuple[Level, ...]:
        """Stored levels, smallest first."""
        out: list[Level] = []
        for level in range(self.max_level, -1, -1):
            w, h = level_size(self.width, self.height, self.max_level - level)
            cols, rows = math.ceil(w / self.tile_size), math.ceil(h / self.tile_size)
            out.append(Level(level, w, h, cols, rows))
            if cols == 1 and rows == 1:
                break
        return tuple(reversed(out))

    @property
    def min_level(self) -> int:
        return self.levels[0].level

    @cached_property
    def count(self) -> int:
        return sum(lv.tiles for lv in self.levels)

    @cached_property
    def _firsts(self) -> dict[int, int]:
        """Level number -> canonical index of its tile (0, 0)."""
        out, n = {}, 0
        for lv in self.levels:
            out[lv.level] = n
            n += lv.tiles
        return out

    def level(self, level: int) -> Level | None:
        if not self.min_level <= level <= self.max_level:
            return None
        return self.levels[level - self.min_level]

    def index(self, level: int, x: int, y: int) -> int | None:
        """Canonical position of tile ``(x, y)`` of ``level``, or None if there is no such
        tile."""
        lv = self.level(level)
        if lv is None or not (0 <= x < lv.columns and 0 <= y < lv.rows):
            return None
        return self._firsts[level] + y * lv.columns + x

    def tiles(self) -> Iterator[tuple[int, int, int]]:
        """``(level, x, y)`` in canonical order."""
        for lv in self.levels:
            for y in range(lv.rows):
                for x in range(lv.columns):
                    yield lv.level, x, y

    def tile_rect(self, level: int, x: int, y: int) -> tuple[int, int, int, int]:
        """``(left, top, width, height)`` of the tile in its level, overlap included."""
        lv = self.level(level)
        if lv is None or self.index(level, x, y) is None:
            raise ValueError("no such tile")
        ts, ov = self.tile_size, self.overlap
        left = x * ts - (ov if x > 0 else 0)
        top = y * ts - (ov if y > 0 else 0)
        right = min(lv.width, (x + 1) * ts + ov)
        bottom = min(lv.height, (y + 1) * ts + ov)
        return left, top, right - left, bottom - top


def max_level_of(width: int, height: int) -> int:
    return math.ceil(math.log2(max(width, height))) if max(width, height) > 1 else 0


def level_size(width: int, height: int, halvings: int) -> tuple[int, int]:
    d = 1 << halvings
    return -(-width // d), -(-height // d)


def scale_exponent(width: int, height: int, *, max_tiles: int, tile_size: int = TILE_SIZE) -> int:
    """How many times to halve the image so its pyramid has at most ``max_tiles`` tiles (0 for
    any ordinary photo). Halving drops the top level and keeps every level below unchanged."""
    k = 0
    while k < 30:
        w, h = level_size(width, height, k)
        if Pyramid(w, h, tile_size).count <= max_tiles or (w == 1 and h == 1):
            return k
        k += 1
    return k


# --- Pack index -------------------------------------------------------------------------------


def encode_offsets(lengths: Sequence[int]) -> bytes:
    """The index for tiles of these lengths, in canonical order."""
    out = bytearray()
    pos = 0
    for n in lengths:
        if n <= 0:
            raise ValueError("a tile has at least one byte")
        out += _U32.pack(pos)
        pos += n
        if pos > MAX_PACK_BYTES:
            raise ValueError("the pack is too large for 32-bit offsets")
    out += _U32.pack(pos)
    return bytes(out)


def span(offsets: bytes, index: int) -> tuple[int, int]:
    """``(start, end)`` (end exclusive) of tile ``index`` in the pack plaintext."""
    if index < 0 or 4 * (index + 2) > len(offsets):
        raise IndexError("no such tile in the index")
    start = _U32.unpack_from(offsets, 4 * index)[0]
    end = _U32.unpack_from(offsets, 4 * index + 4)[0]
    if end <= start:
        raise ValueError("damaged tile index")
    return start, end


def offsets_count(offsets: bytes) -> int:
    """Number of tiles an index describes."""
    return max(0, len(offsets) // 4 - 1)


def window_cache_key(key: str, ct_start: int, ct_end: int) -> str:
    """Ciphertext cache name of the chunk window ``[ct_start, ct_end]`` of a large object (a
    tile read through ``EncryptedStore.get_range(..., cache_window=True)``)."""
    return f"{key}#{ct_start}-{ct_end}"
