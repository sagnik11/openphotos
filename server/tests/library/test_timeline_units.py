"""The timeline index without a database (OP-034): the binary format, quantisation, the ETag,
and the size and encoding time of a synthetic 100 000-item library."""

import gzip
import random
import time
import uuid
from datetime import datetime

from timelinekit import decode

from openphotos.api.compress import accepts_gzip
from openphotos.api.timeline import _matches  # pyright: ignore[reportPrivateUsage]
from openphotos.ids import uuid7
from openphotos.library import timeline
from openphotos.library.filters import Filter
from openphotos.library.timeline import (
    FLAG_FAVORITE,
    FLAG_FOREIGN,
    FLAG_PAIR,
    FLAG_RAW,
    FLAG_VIDEO,
    IndexRow,
)

EPOCH = datetime(1970, 1, 1)


def us(value: datetime) -> int:
    return (value - EPOCH) // (datetime(1970, 1, 1, 0, 0, 0, 1) - EPOCH)


def row(**over: object) -> IndexRow:
    base: dict[str, object] = {
        "width": 6000,
        "height": 4000,
        "kind": "photo",
        "preview_status": "ready",
        "color": b"\x80\x40\x20",
    }
    base.update(over)
    asset_id = base.pop("id", None) or uuid7().bytes
    key = base.pop("key_us", None) or us(datetime(2024, 12, 14, 23, 30, 0, 123456))
    return timeline.make_row(asset_id, key, **base)  # type: ignore[arg-type]


def test_an_empty_index_is_just_the_header() -> None:
    data = timeline.encode_index([], 7)
    assert len(data) == 32 == timeline.encoded_size(0, 0)
    out = decode(data)
    assert (out.version, out.count, out.sync_token, out.ids) == (1, 0, 7, [])


def test_round_trip_of_every_field() -> None:
    rows = [
        row(),
        row(kind="video", width=1920, height=1080, duration_ms=61_500, preview_status=None),
        row(is_raw=True, paired=False, preview_status="unsupported", color=None),
        row(paired=True, favorite=True, preview_status="failed", width=None, height=None),
        row(foreign=True, favorite=True),
        row(key_us=us(datetime(1899, 12, 31, 23, 59, 59, 999999))),
    ]
    data = timeline.encode_index(rows, 2**40)
    assert len(data) == timeline.encoded_size(len(rows), 1)
    out = decode(data)
    assert out.sync_token == 2**40
    assert out.ids == [uuid.UUID(bytes=r.id) for r in rows]
    assert out.keys_us == [r.key_us for r in rows]  # microseconds are exact, before 1970 too
    assert out.videos == {1: 61_500}
    assert out.aspects[0] == timeline.quantize_aspect(3, 2)
    assert out.aspects[3] == 0  # dimensions unknown
    assert out.colors[2] == 0
    assert out.colors[0] == ((0x80 >> 3) << 11) | ((0x40 >> 2) << 5) | (0x20 >> 3)
    preview = [(f >> timeline.PREVIEW_SHIFT) & 3 for f in out.flags]
    assert preview == [1, 0, 3, 2, 1, 1]
    assert out.flags[0] & 0b1100_1111 == 0
    assert out.flags[1] & FLAG_VIDEO
    assert out.flags[2] & FLAG_RAW and not out.flags[2] & FLAG_PAIR
    assert out.flags[3] & FLAG_PAIR and out.flags[3] & FLAG_FAVORITE
    # Another library's asset never shows the owner's favorite.
    assert out.flags[4] & FLAG_FOREIGN and not out.flags[4] & FLAG_FAVORITE


def test_aspect_quantisation() -> None:
    assert timeline.quantize_aspect(1000, 1000) == 32768
    assert timeline.quantize_aspect(None, 10) == 0
    assert timeline.quantize_aspect(10, 0) == 0
    for w, h in ((6000, 4000), (4000, 6000), (12000, 1000), (1080, 2400), (1, 200), (37, 11)):
        q = timeline.quantize_aspect(w, h)
        back = timeline.aspect_of(q)
        assert back is not None
        assert abs(back / (w / h) - 1) < 0.0001  # well under a pixel on any tile
    # Beyond 256:1 the value clamps (and stays non-zero, which would mean "unknown").
    assert timeline.quantize_aspect(100_000, 1) == 65535
    assert timeline.quantize_aspect(1, 100_000) == 1


def test_black_is_not_no_colour() -> None:
    assert timeline.rgb565(b"\0\0\0") == 1
    assert timeline.rgb565(None) == 0
    assert timeline.rgb565(b"\xff\xff\xff") == 0xFFFF
    assert timeline.rgb565(b"\x01") == 0


def test_bad_ids_are_refused() -> None:
    try:
        timeline.encode_index([row(id=b"short")], 0)
    except ValueError:
        return
    raise AssertionError("expected ValueError")


def test_100k_items_fit_in_3_mb_before_compression() -> None:
    """The OP-034 budget. A synthetic library shaped like the owner's: bursts and sessions over
    twenty years, mostly 3:2 DSLR frames in both orientations, phone shots, some panoramas and
    screenshots, 5 % videos, 10 % RAW+JPEG pairs."""
    rnd = random.Random(34)
    n = 100_000
    key = us(datetime(2026, 12, 1))
    rows: list[IndexRow] = []
    shapes = [(6000, 4000)] * 6 + [(4000, 6000)] * 3 + [(4032, 3024), (1170, 2532), (12000, 2000)]
    for _ in range(n):
        key -= rnd.choice((1, 1, 200_000, 2_000_000, 60_000_000, 3_600_000_000, 86_400_000_000))
        width, height = rnd.choice(shapes)
        video = rnd.random() < 0.05
        rows.append(
            row(
                key_us=key,
                width=width,
                height=height,
                kind="video" if video else "photo",
                duration_ms=rnd.randint(1_000, 600_000) if video else None,
                paired=not video and rnd.random() < 0.1,
                favorite=rnd.random() < 0.03,
                color=bytes(rnd.randrange(256) for _ in range(3)),
            )
        )
    videos = sum(bool(r.flags & FLAG_VIDEO) for r in rows)
    started = time.perf_counter()
    data = timeline.encode_index(rows, 123_456)
    encode_s = time.perf_counter() - started
    started = time.perf_counter()
    packed = timeline.gzip_payload(data)
    gzip_s = time.perf_counter() - started
    print(
        f"\ntimeline index, {n} items ({videos} videos): {len(data)} bytes "
        f"({len(data) / n:.2f} B/item), gzip {len(packed)} bytes "
        f"({len(packed) / n:.2f} B/item); encode {encode_s * 1000:.0f} ms, "
        f"gzip {gzip_s * 1000:.0f} ms"
    )
    assert len(data) == timeline.encoded_size(n, videos)
    assert len(data) < 3_000_000
    assert gzip.decompress(packed) == data
    assert len(packed) < len(data)
    assert encode_s < 2.0  # about 0.15 s on a laptop; generous for a shared CI runner
    out = decode(data)
    assert out.count == n
    assert out.keys_us == sorted(out.keys_us, reverse=True)


def test_the_etag_follows_viewer_filter_and_every_sequence() -> None:
    me, other = uuid7(), uuid7()
    flt = Filter()
    base = timeline.index_etag(me, flt, {me: 5})
    assert base == timeline.index_etag(me, Filter(), {me: 5})
    assert base.startswith("tl1-")
    assert len(base) == 36
    assert base != timeline.index_etag(me, flt, {me: 6})
    # Someone included their locations for this viewer, or took it back (OP-063).
    assert base != timeline.index_etag(me, flt, {me: 5}, grants=[("album", "library")])
    assert base != timeline.index_etag(other, flt, {other: 5})
    assert base != timeline.index_etag(me, Filter(favorite=True), {me: 5})
    assert base != timeline.index_etag(me, Filter(kinds=("video",)), {me: 5})
    assert base != timeline.index_etag(me, Filter(taken_from=datetime(2024, 1, 1)), {me: 5})
    album = Filter(albums=(uuid7(),))
    assert timeline.index_etag(me, album, {me: 5, other: 1}) != timeline.index_etag(
        me, album, {me: 5, other: 2}
    )
    # File-name search is case-insensitive, so its case does not change the payload.
    assert timeline.index_etag(me, Filter(q="IMG"), {me: 1}) == timeline.index_etag(
        me, Filter(q="img"), {me: 1}
    )


def test_accept_encoding_and_if_none_match_parsing() -> None:
    assert accepts_gzip("gzip, deflate, br")
    assert accepts_gzip("br;q=1.0, gzip;q=0.8")
    assert accepts_gzip("*")
    assert accepts_gzip("*;q=0, gzip")
    assert not accepts_gzip("gzip;q=0")
    assert not accepts_gzip("*, gzip;q=0")
    assert not accepts_gzip("gzip;q=x")
    assert not accepts_gzip("br")
    assert not accepts_gzip(None)
    tag = "tl1-abc"
    assert _matches('"tl1-abc"', tag)
    assert _matches('"tl1-abc-gzip"', tag)
    assert _matches('W/"tl1-abc"', tag)
    assert _matches('"x", "tl1-abc"', tag)
    assert _matches("*", tag)
    assert not _matches('"tl1-abd"', tag)
    assert not _matches(None, tag)
