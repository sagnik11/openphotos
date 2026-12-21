"""The sized thumbnail set (``thumb_s``, ``thumb_m``): sizes by short edge with a long-edge cap,
never enlarged, WebP quality and byte budgets on photo-like pictures, orientation, the sandbox
round trip and the version bump that makes ``rerun_stale`` regenerate old libraries.

No database. Byte bounds are generous on purpose: they catch a quality setting that is off by a
lot (a thumbnail ten times too big), not a libwebp upgrade that shifts sizes by a few percent."""

import json
import sys
from functools import cache

import imagekit as ik
import pytest
import pyvips

from openphotos.jobs.stages import STAGE_THUMB
from openphotos.media import derive, sandbox
from openphotos.media.derive import Derived, make_derivatives
from openphotos.media.sandbox import SandboxLimits
from openphotos.media.sizes import (
    THUMB_M,
    THUMB_S,
    THUMB_SPECS,
    longest_edge_needed,
    thumb_dimensions,
    thumb_entries,
    thumb_sizes,
)

KB = 1024
SHAPES = {
    "landscape": (1800, 1200),
    "portrait": (1200, 1800),
    "square": (1200, 1200),
    "panorama": (3600, 1200),
}
LIMITS = SandboxLimits(timeout=120, memory_bytes=8 * 1024**3, max_pixels=50_000_000)


@cache
def photo(shape: str) -> tuple[bytes, Derived]:
    width, height = SHAPES[shape]
    data = ik.photo_like(7, width, height).jpegsave_buffer(Q=90)
    return data, make_derivatives(data, max_pixels=10**9)


def sized(result: Derived, name: str) -> bytes:
    return next(t.data for t in result.sized if t.name == name)


def webp(data: bytes) -> pyvips.Image:
    image = pyvips.Image.new_from_buffer(data, "")
    assert image.get("vips-loader") == "webpload_buffer"
    return image


# --- The size rule ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("size", "thumb_s", "thumb_m"),
    [
        ((6000, 4000), (300, 200), (600, 400)),  # 3:2 landscape
        ((4000, 6000), (200, 300), (400, 600)),  # portrait
        ((3000, 3000), (200, 200), (400, 400)),  # square
        ((4000, 3000), (267, 200), (533, 400)),  # 4:3
        ((12000, 3000), (600, 150), (1200, 300)),  # 4:1 panorama: the long edge is capped at 3x
        ((3000, 12000), (150, 600), (300, 1200)),
        ((300, 200), (300, 200), (300, 200)),  # smaller than both targets: never enlarged
        ((500, 300), (333, 200), (500, 300)),  # between them: thumb_m is the picture itself
        ((1, 1), (1, 1), (1, 1)),
        ((10000, 1), (600, 1), (1200, 1)),  # a hair of a picture still gets a valid size
    ],
)
def test_dimensions_by_short_edge_with_a_long_edge_cap(
    size: tuple[int, int], thumb_s: tuple[int, int], thumb_m: tuple[int, int]
) -> None:
    assert thumb_dimensions(*size, THUMB_S) == thumb_s
    assert thumb_dimensions(*size, THUMB_M) == thumb_m
    assert thumb_sizes(*size) == {"thumb_s": thumb_s, "thumb_m": thumb_m}


def test_a_thumbnail_keeps_the_aspect_ratio_within_a_pixel() -> None:
    for width, height in ((6016, 4016), (5472, 3648), (4032, 3024), (3000, 2001), (7952, 5304)):
        for spec in THUMB_SPECS:
            w, h = thumb_dimensions(width, height, spec)
            assert min(w, h) == spec.short_edge
            assert abs(w / h - width / height) <= 1 / min(w, h)


def test_the_decoder_shrinks_only_as_far_as_the_largest_thumbnail_needs() -> None:
    assert longest_edge_needed(6000, 4000) == 600
    assert longest_edge_needed(12000, 3000) == 1200
    assert longest_edge_needed(300, 200) == 300
    assert derive._base_edge(6000, 4000, want_preview=False) == 600
    assert derive._base_edge(3000, 2000, want_preview=False) == 600  # not below the 256 px thumb
    assert derive._base_edge(60, 40, want_preview=False) == derive.THUMB_SIZE
    assert derive._base_edge(6000, 4000, want_preview=True) == derive.PREVIEW_SIZE


@pytest.mark.parametrize("size", [(0, 10), (10, 0), (-1, 5)])
def test_a_picture_without_pixels_has_no_thumbnail_size(size: tuple[int, int]) -> None:
    with pytest.raises(ValueError, match="positive"):
        thumb_dimensions(*size, THUMB_S)
    assert thumb_entries(*size, {"thumb_s": "x"}) == []


def test_entries_for_srcset_list_what_exists_narrowest_first() -> None:
    versions = {"thumb_m": "m1", "thumb": "t1", "thumb_s": "s1", "preview": "p1", "original": "o1"}
    entries = thumb_entries(6000, 4000, versions)
    assert [(e.variant, e.width, e.height, e.version) for e in entries] == [
        ("thumb", 256, 171, "t1"),
        ("thumb_s", 300, 200, "s1"),
        ("thumb_m", 600, 400, "m1"),
    ]
    only_old = thumb_entries(6000, 4000, {"thumb": "t1"})  # a library not regenerated yet
    assert [e.variant for e in only_old] == ["thumb"]
    assert thumb_entries(6000, 4000, {}) == []


# --- What the decoder writes ------------------------------------------------------------------


@pytest.mark.parametrize("shape", SHAPES)
def test_files_have_the_size_the_rule_gives_and_say_so(shape: str) -> None:
    _, result = photo(shape)
    expected = thumb_sizes(result.width, result.height)
    assert [t.name for t in result.sized] == ["thumb_s", "thumb_m"]
    for entry in result.sized:
        image = webp(entry.data)
        assert (image.width, image.height) == entry.size == expected[entry.name]
        assert {b"EXIF", b"XMP ", b"ICCP"}.isdisjoint(ik.webp_chunks(entry.data))
    # The 256 px thumbnail is still made, for clients that predate the set.
    assert max(result.thumb_size) == derive.THUMB_SIZE


@pytest.mark.parametrize("shape", SHAPES)
def test_byte_budgets_per_size(shape: str) -> None:
    _, result = photo(shape)
    small, medium = len(sized(result, "thumb_s")), len(sized(result, "thumb_m"))
    # Measured on this fixture: thumb_s 6 to 8 KB, thumb_m 17 to 23 KB (a panorama has three
    # times the pixels of a 3:2 picture at the same short edge, so it is the largest).
    if shape == "panorama":
        assert 3 * KB < small < 40 * KB and 8 * KB < medium < 100 * KB
    else:
        assert 3 * KB < small < 25 * KB and 8 * KB < medium < 70 * KB
    assert small < medium < 8 * small
    assert small < len(result.thumb) * 3 or shape == "panorama"  # not out of line with thumb256


@pytest.mark.parametrize("shape", ["landscape", "portrait"])
def test_quality_is_close_to_a_direct_resize_of_the_source(shape: str) -> None:
    data, result = photo(shape)
    source = pyvips.Image.new_from_buffer(data, "")
    for entry in result.sized:
        reference = source.thumbnail_image(entry.size[0], height=entry.size[1], size="force")
        decoded = webp(entry.data).colourspace("srgb")
        error = (decoded.cast("float") - reference.cast("float")).abs().avg()
        assert error < 14, (entry.name, error)  # grain at 8 bits: mean absolute error in levels


def test_thumb_m_is_better_than_thumb_s_at_the_same_scale() -> None:
    """Encoding quality rises with the size: the 2x file is not just a bigger copy."""
    assert THUMB_M.quality <= THUMB_S.quality  # tuned per size: the bigger file is spent wisely
    _, result = photo("landscape")
    assert len(sized(result, "thumb_m")) / len(sized(result, "thumb_s")) < 4  # 4x the pixels


@pytest.mark.parametrize("o", range(1, 9))
def test_sized_thumbnails_are_upright_for_every_orientation(o: int) -> None:
    result = make_derivatives(ik.oriented_jpeg(o), max_pixels=10**8)
    assert (result.width, result.height) == (ik.DISPLAY_W, ik.DISPLAY_H)
    for entry in result.sized:
        image = webp(entry.data)
        assert (image.width, image.height) == (ik.DISPLAY_W, ik.DISPLAY_H)  # never enlarged
        colors = ik.quadrant_colors(image)
        assert ik.close(colors["tl"], ik.RED), (o, entry.name, colors)
        assert ik.close(colors["br"], ik.YELLOW), (o, entry.name, colors)


@pytest.mark.parametrize("o", [6, 8])
def test_sideways_photos_get_sizes_of_the_upright_picture(o: int) -> None:
    stored = ik.photo_like(3, 900, 1350)  # stored portrait, displays as 1350 x 900
    data = ik.with_orientation(stored, o).jpegsave_buffer(Q=85)
    result = make_derivatives(data, max_pixels=10**9, want_preview=False)
    assert (result.width, result.height) == (1350, 900)
    assert {t.name: t.size for t in result.sized} == {"thumb_s": (300, 200), "thumb_m": (600, 400)}
    assert result.preview is None


def test_without_a_preview_the_sizes_are_the_same() -> None:
    data, with_preview = photo("landscape")
    without = make_derivatives(data, max_pixels=10**9, want_preview=False)
    assert [t.size for t in without.sized] == [t.size for t in with_preview.sized]
    assert without.preview is None


def test_a_small_picture_is_not_enlarged() -> None:
    data = ik.photo_like(2, 300, 200).jpegsave_buffer(Q=90)
    result = make_derivatives(data, max_pixels=10**8)
    assert {t.name: t.size for t in result.sized} == {"thumb_s": (300, 200), "thumb_m": (300, 200)}


def test_a_small_embedded_preview_gives_smaller_files_not_enlarged_ones() -> None:
    """A RAW records its own size (6000 x 4000) but may only have a 300 x 200 preview JPEG."""
    data = ik.photo_like(2, 300, 200).jpegsave_buffer(Q=90)
    result = make_derivatives(data, max_pixels=10**8, size=(6000, 4000), source="embedded")
    assert (result.width, result.height) == (6000, 4000)
    assert {t.name: t.size for t in result.sized} == {"thumb_s": (300, 200), "thumb_m": (300, 200)}


def test_a_large_embedded_preview_uses_the_recorded_size() -> None:
    data = ik.photo_like(2, 1620, 1080).jpegsave_buffer(Q=90)
    result = make_derivatives(data, max_pixels=10**8, size=(6000, 4000), source="embedded")
    assert {t.name: t.size for t in result.sized} == thumb_sizes(6000, 4000)


def test_derive_from_image_makes_the_set_too() -> None:
    """The path of video posters and developed RAW files."""
    image = ik.photo_like(4, 2000, 1000)
    result = derive.derive_from_image(image, want_preview=True, fmt="png", width=2000, height=1000)
    assert {t.name: t.size for t in result.sized} == {"thumb_s": (400, 200), "thumb_m": (800, 400)}
    assert result.preview_size == (2000, 1000)


# --- The sandbox ------------------------------------------------------------------------------


@pytest.mark.anyio
async def test_the_decoder_child_returns_the_set() -> None:
    data, direct = photo("portrait")
    outcome = await sandbox.decode(data, LIMITS)
    assert [(t.name, t.size) for t in outcome.derived.sized] == [
        (t.name, t.size) for t in direct.sized
    ]
    for got, want in zip(outcome.derived.sized, direct.sized, strict=True):
        assert webp(got.data).width == want.size[0]
        assert len(got.data) == len(want.data)  # the same encoder settings in the child
    assert outcome.derived.thumb == direct.thumb and outcome.derived.preview == direct.preview


@pytest.mark.anyio
async def test_a_child_that_answers_without_sizes_is_still_understood() -> None:
    """An answer in the old format (two parts) has an empty set: no crash, no thumb_s."""
    outcome = await sandbox.decode(
        b"x", LIMITS, command=[sys.executable, "-I", "-c", fake_child(sized=None)]
    )
    assert outcome.derived.sized == () and outcome.derived.thumb == b"abc"


@pytest.mark.anyio
async def test_a_child_whose_sizes_and_parts_disagree_is_refused() -> None:
    code = fake_child(sized=[{"name": "thumb_s", "size": [4, 3]}])  # one size, no part for it
    with pytest.raises(sandbox.SandboxError) as info:
        await sandbox.decode(b"x", LIMITS, command=[sys.executable, "-I", "-c", code])
    assert info.value.code == "output"


def fake_child(*, sized: list[dict[str, object]] | None) -> str:
    """Python source of a decoder that answers ``abc`` as the thumbnail and no preview."""
    header: dict[str, object] = {
        "ok": True,
        "network": "none",
        "format": "jpeg",
        "width": 4,
        "height": 3,
        "thumb_size": [4, 3],
        "preview_size": None,
        "phash": 1,
        "thumbhash": "00",
        "color": "000000",
        "parts": [3, 0],
    }
    if sized is not None:
        header["sized"] = sized
    line = json.dumps(header).encode() + b"\n" + b"abc"
    return f"import sys; sys.stdout.buffer.write({line!r})"


# --- Versions ---------------------------------------------------------------------------------


def test_the_version_names_the_sizes_and_qualities() -> None:
    assert derive.DERIVE_VERSION.startswith("3:")
    for spec in THUMB_SPECS:
        assert spec.tag in derive.DERIVE_VERSION
    assert derive.DERIVE_VERSION != "2:t256:p2048:q80"  # what libraries were made under


def test_the_thumb_stage_runs_under_that_version() -> None:
    from openphotos.jobs.registry import load_handlers

    assert load_handlers()[STAGE_THUMB].version == derive.DERIVE_VERSION
