"""Deep-zoom geometry and the pack index (OP-039): pure functions, no libvips, no database."""

import math

import pytest

from openphotos.config import Settings
from openphotos.crypto.store import fetch_window, window_key
from openphotos.jobs.periodic import periodic_stages
from openphotos.jobs.stages import STAGE_TILES_BACKFILL
from openphotos.jobs.tiles import TILES_VERSION, params_for, wants_tiles
from openphotos.media.pyramid import (
    Pyramid,
    encode_offsets,
    level_size,
    max_level_of,
    offsets_count,
    scale_exponent,
    span,
    window_cache_key,
)
from openphotos.media.sandbox import SandboxError, check_tile_header
from openphotos.media.tiles import TileParams


def test_24_mp_photo() -> None:
    p = Pyramid(6000, 4000)
    assert p.max_level == 13 and p.min_level == 9
    assert [(lv.level, lv.width, lv.height, lv.columns, lv.rows) for lv in p.levels] == [
        (9, 375, 250, 1, 1),
        (10, 750, 500, 2, 1),
        (11, 1500, 1000, 3, 2),
        (12, 3000, 2000, 6, 4),
        (13, 6000, 4000, 12, 8),
    ]
    assert p.count == 1 + 2 + 6 + 24 + 96 == 129


def test_50_mp_photo_object_count() -> None:
    """What the PR description quotes: a 50 MP 3:2 photo has 282 tiles in one pack."""
    p = Pyramid(8660, 5773)
    assert p.levels[-1].tiles == 17 * 12
    assert p.count == 282


def test_60_mp_photo() -> None:
    p = Pyramid(9504, 6336)
    assert p.count == 346  # as dzsave wrote for the benchmark image (codecs.md 10)
    assert p.levels[-1].columns == 19 and p.levels[-1].rows == 13


@pytest.mark.parametrize(
    ("w", "h"),
    [(30000, 3000), (3000, 30000), (100_000, 1200), (8193, 3001), (4097, 17)],
)
def test_panoramas_and_odd_sizes(w: int, h: int) -> None:
    p = Pyramid(w, h)
    top = p.levels[-1]
    assert (top.width, top.height) == (w, h)
    assert top.columns == math.ceil(w / 512) and top.rows == math.ceil(h / 512)
    assert p.levels[0].tiles == 1
    for lower, upper in zip(p.levels, p.levels[1:], strict=False):  # each level halves, rounding up
        assert upper.level == lower.level + 1
        assert lower.width == math.ceil(upper.width / 2) and lower.height == math.ceil(
            upper.height / 2
        )
    assert p.max_level == math.ceil(math.log2(max(w, h)))
    assert p.count == len(list(p.tiles()))


def test_small_images_have_one_level() -> None:
    assert [lv.level for lv in Pyramid(512, 512).levels] == [9]
    assert Pyramid(513, 513).count == 1 + 4
    assert Pyramid(5, 7).levels[0].level == 3 and Pyramid(1, 1).count == 1
    assert max_level_of(1, 1) == 0 and level_size(5, 7, 1) == (3, 4)


def test_canonical_order_and_index() -> None:
    p = Pyramid(1500, 1000)
    order = list(p.tiles())
    assert order[0] == (9, 0, 0)  # smallest level first, then rows, then columns
    assert order[1:3] == [(10, 0, 0), (10, 1, 0)]
    assert order[3:6] == [(11, 0, 0), (11, 1, 0), (11, 2, 0)]
    for i, (level, x, y) in enumerate(order):
        assert p.index(level, x, y) == i
    assert p.index(11, 3, 0) is None and p.index(11, 0, 2) is None
    assert p.index(8, 0, 0) is None and p.index(12, 0, 0) is None
    assert p.index(11, -1, 0) is None


def test_tile_rect_has_overlap_on_inner_edges_only() -> None:
    p = Pyramid(1500, 1000)
    assert p.tile_rect(11, 0, 0) == (0, 0, 513, 513)
    assert p.tile_rect(11, 1, 0) == (511, 0, 514, 513)
    assert p.tile_rect(11, 2, 1) == (1023, 511, 477, 489)  # right and bottom edges: no overlap
    assert p.tile_rect(9, 0, 0) == (0, 0, 375, 250)
    with pytest.raises(ValueError):
        p.tile_rect(11, 3, 0)


def test_bad_geometry_is_refused() -> None:
    for args in ((0, 10), (10, 0)):
        with pytest.raises(ValueError):
            Pyramid(*args)
    with pytest.raises(ValueError):
        Pyramid(100, 100, tile_size=8)


def test_scale_exponent_drops_top_levels_until_the_cap_fits() -> None:
    assert scale_exponent(9504, 6336, max_tiles=4096) == 0
    full = Pyramid(40000, 30000)  # 1.2 GP: over the cap
    assert full.count > 4096
    k = scale_exponent(40000, 30000, max_tiles=4096)
    halved = Pyramid(*level_size(40000, 30000, k))
    assert halved.count <= 4096 and k >= 1
    # The levels that remain are exactly the full pyramid's lower levels.
    assert [(lv.width, lv.height) for lv in halved.levels] == [
        (lv.width, lv.height) for lv in full.levels[: len(halved.levels)]
    ]


def test_offsets_round_trip() -> None:
    lengths = [10, 1, 70_000, 3]
    index = encode_offsets(lengths)
    assert len(index) == 4 * (len(lengths) + 1) and offsets_count(index) == 4
    assert [span(index, i) for i in range(4)] == [
        (0, 10),
        (10, 11),
        (11, 70_011),
        (70_011, 70_014),
    ]
    with pytest.raises(IndexError):
        span(index, 4)
    with pytest.raises(ValueError):
        encode_offsets([5, 0])
    with pytest.raises(ValueError):
        encode_offsets([1 << 31, 1 << 31])  # over 4 GiB


def test_window_keys_follow_the_ranged_read() -> None:
    size = 300_000
    plan, fetch = fetch_window(70_000, 80_000, size, 16)
    assert plan.first_chunk == 1 and fetch.start == plan.ct_start
    assert window_key("d/ab/x", 70_000, 80_000, size, 16) == window_cache_key(
        "d/ab/x", plan.ct_start, plan.ct_end
    )
    _, first = fetch_window(0, 100, size, 16)
    assert first.start == 0  # chunk 0: fetched with the header, which is compared too


def test_tile_header_checks() -> None:
    params = TileParams()
    good = {"width": 1500, "height": 1000, "tile_size": 512, "overlap": 1, "format": "webp"}
    good["source"] = "image"
    check_tile_header(good, [100] * 9, params)
    for bad, parts in (
        ({**good, "format": "jpeg"}, [100] * 9),
        ({**good, "tile_size": 256}, [100] * 9),
        ({**good, "source": "elsewhere"}, [100] * 9),
        ({**good, "width": 0}, [100] * 9),
        (good, [100] * 8),
        (good, [100] * 8 + [0]),
        (good, [100] * 8 + [5 * 1024 * 1024]),
        ({k: v for k, v in good.items() if k != "height"}, [100] * 9),
    ):
        with pytest.raises(SandboxError) as err:
            check_tile_header(bad, parts, params)
        assert err.value.code == "output"
    with pytest.raises(SandboxError):
        check_tile_header({**good, "width": 40000, "height": 30000}, [1] * 5000, params)


def test_which_photos_get_tiles() -> None:
    settings = Settings(log_format="console")
    assert wants_tiles(settings, "photo", 6000, 4000)
    assert wants_tiles(settings, "photo", 3000, 4097)
    assert not wants_tiles(settings, "photo", 4096, 3000)  # above the threshold, not at it
    assert not wants_tiles(settings, "video", 7680, 4320)
    assert not wants_tiles(settings, "photo", None, None)
    assert not wants_tiles(Settings(log_format="console", tiles="off"), "photo", 6000, 4000)
    assert wants_tiles(Settings(log_format="console", tiles_min_long_edge=2048), "photo", 3000, 2)


def test_settings_reach_the_child_and_the_scheduler() -> None:
    settings = Settings(log_format="console", tiles_max_tiles=1000, decode_memory_mb=2048)
    params = params_for(settings)
    assert params.max_tiles == 1000 and params.memory_budget == 1024**3
    assert TileParams.from_request(params.to_request()) == params
    assert TILES_VERSION.startswith("1:512+1:webp:q82")
    stages = [p.stage for p in periodic_stages(settings)]
    assert STAGE_TILES_BACKFILL in stages
    off = Settings(log_format="console", tiles_backfill_interval_minutes=0)
    assert STAGE_TILES_BACKFILL not in [p.stage for p in periodic_stages(off)]
