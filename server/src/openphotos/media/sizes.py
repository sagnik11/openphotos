"""The sized thumbnail set: what ``thumb_s`` and ``thumb_m`` are, and how big each one comes out.

The photo grid shows justified rows about 180 to 240 CSS px tall, so what matters is the height of
a tile, not the length of its long edge. The set is sized by the SHORT edge:

* ``thumb_s``: short edge 200 px, for 1x screens and the dense, zoomed-out views;
* ``thumb_m``: short edge 400 px, for 2x screens.

A panorama would get a very long file at a fixed short edge, so the long edge is capped at three
times the short edge (the tile is then slightly smaller than the row it sits in). Nothing is ever
enlarged: a picture smaller than the target keeps its own size.

Pure functions, no libvips: the server uses ``thumb_dimensions`` to tell a client how wide each
file is (the ``w`` descriptor of ``srcset``) from the asset's recorded size, and the decoder child
uses the same function to size the files, so the two always agree.
"""

from collections.abc import Mapping
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class ThumbSpec:
    name: str  # variant name in the URL and stored_objects.role
    short_edge: int
    long_cap: int  # longest allowed long edge, for panoramas
    quality: int  # WebP quality, tuned per size (docs: server/README.md, "Thumbnail sizes")

    @property
    def tag(self) -> str:
        return f"{self.name}:{self.short_edge}x{self.long_cap}q{self.quality}"


THUMB_S = ThumbSpec("thumb_s", short_edge=200, long_cap=600, quality=75)
THUMB_M = ThumbSpec("thumb_m", short_edge=400, long_cap=1200, quality=70)
THUMB_SPECS: tuple[ThumbSpec, ...] = (THUMB_S, THUMB_M)
WEBP_EFFORT = 6  # slower encode, about 10 % smaller files; a thumbnail is encoded once


def thumb_dimensions(width: int, height: int, spec: ThumbSpec) -> tuple[int, int]:
    """Size of ``spec``'s file for an upright picture of ``width`` x ``height`` pixels."""
    if width <= 0 or height <= 0:
        raise ValueError("a picture has a positive size")
    scale = min(spec.short_edge / min(width, height), spec.long_cap / max(width, height), 1.0)
    return max(1, round(width * scale)), max(1, round(height * scale))


def thumb_sizes(width: int, height: int) -> dict[str, tuple[int, int]]:
    """Variant name to (width, height) for the whole set."""
    return {spec.name: thumb_dimensions(width, height, spec) for spec in THUMB_SPECS}


def longest_edge_needed(width: int, height: int) -> int:
    """The longest edge any thumbnail of the set has: the decoder shrinks the source to this."""
    return max(max(thumb_dimensions(width, height, spec)) for spec in THUMB_SPECS)


LEGACY_THUMB = "thumb"  # the original ``thumb256``: 256 px long edge
LEGACY_LONG_EDGE = 256


@dataclass(frozen=True, slots=True)
class ThumbEntry:
    """One thumbnail a client can use in ``srcset``."""

    variant: str  # thumb_s, thumb, thumb_m: the URL segment
    width: int  # of the file; exact for photos, within a pixel for videos and small RAW previews
    height: int
    version: str  # the ``?v=`` that makes the URL immutable


def thumb_entries(width: int, height: int, versions: Mapping[str, str]) -> list[ThumbEntry]:
    """The thumbnails that exist (``versions``: variant name to version) with their sizes, the
    narrowest first. ``width`` and ``height`` are the asset's, after orientation."""
    if width <= 0 or height <= 0:
        return []
    out = []
    for spec in THUMB_SPECS:
        if spec.name in versions:
            w, h = thumb_dimensions(width, height, spec)
            out.append(ThumbEntry(spec.name, w, h, versions[spec.name]))
    if LEGACY_THUMB in versions:
        scale = min(LEGACY_LONG_EDGE / max(width, height), 1.0)
        out.append(
            ThumbEntry(
                LEGACY_THUMB,
                max(1, round(width * scale)),
                max(1, round(height * scale)),
                versions[LEGACY_THUMB],
            )
        )
    return sorted(out, key=lambda e: (e.width, e.variant))
