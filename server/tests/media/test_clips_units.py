"""Clips and pictures out of large videos, the parts that need no ffmpeg: sample tables (whole,
damaged and hostile), what is read from the bucket, the file a clip becomes, turns and cancelling.
``test_clips.py`` does the same with real videos."""

import asyncio
import os
import random
import struct
import time
from collections.abc import AsyncIterator, MutableMapping
from fractions import Fraction
from pathlib import Path
from typing import Any

import clipkit as ck
import numpy as np
import pytest

from openphotos.config import Settings
from openphotos.crypto.store import EncryptedStore
from openphotos.media import clips, frames, mp4cut, ranges
from openphotos.media.clips import Clip, Video, VideoCuts
from openphotos.media.delivery import DecryptedStream
from openphotos.media.mp4index import Movie, Unindexed, ints, read_index
from openphotos.storage.errors import NotFound

pytestmark = pytest.mark.anyio

F = Fraction


async def index(data: bytes) -> Movie:
    async def read(offset: int, length: int) -> bytes:
        assert offset >= 0 and length > 0 and offset + length <= len(data)
        return data[offset : offset + length]

    return await read_index(read, len(data))


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(scratch_dir=tmp_path / "scratch")


@pytest.fixture
def bucket() -> ck.LazyBucket:
    return ck.LazyBucket()


def stored(bucket: ck.LazyBucket, tmp_path: Path, data: bytes) -> Video:
    path = tmp_path / "clip.mov"
    path.write_bytes(data)
    return ck.video(bucket.add(path))


async def body(clip: Clip) -> bytes:
    return b"".join([piece async for piece in clip.body])


# --- The index ------------------------------------------------------------------------------------


async def test_tables_say_which_bytes_hold_which_moment() -> None:
    made = ck.Handmade()
    data = made.build()
    movie = await index(data)
    samples = movie.video.samples
    assert movie.length == 10
    assert movie.audio is not None and movie.audio.samples.unit == 4
    offsets, sizes, _ = samples.locate(100, 140)
    for i, (at, size) in enumerate(zip(offsets.tolist(), sizes.tolist(), strict=True), start=100):
        assert data[at : at + size] == made.picture(i)
    # Decoding order I P B B: the picture on at the third moment is the fourth in the file.
    assert [samples.shown_at(1000 + 1000 * i) for i in range(5)] == [0, 2, 3, 1, 5]
    assert samples.key_for(45) == 30
    assert samples.nearest_key(50) == 60


async def test_an_index_of_the_first_and_the_last_kind_takes_one_and_two_reads() -> None:
    data = ck.Handmade().build()
    at = data.index(b"moov") - 4
    big = data[:at] + ck.box(b"free", bytes(3_000_000)) + data[at:]
    front = data[:20] + data[at:] + data[20:at]
    reads: list[tuple[int, int]] = []

    for file, count in ((front, 1), (big, 2)):

        async def read(offset: int, length: int, file: bytes = file) -> bytes:
            reads.append((offset, length))
            return file[offset : offset + length]

        reads.clear()
        await read_index(read, len(file))
        assert len(reads) == count


@pytest.mark.parametrize(
    ("name", "data"),
    [
        ("empty", b"\0" * 8),
        ("text", b"this is not a video at all, really"),
        ("no index", ck.box(b"ftyp", b"qt  ") + ck.box(b"mdat", bytes(100))),
        ("cut short", ck.Handmade().build()[:-500]),
        ("fragments", ck.Handmade(extra=ck.box(b"mvex", b"")).build()),
        ("fragment first", ck.box(b"ftyp", b"isom") + ck.box(b"moof", b"")),
        ("compressed", ck.Handmade(extra=ck.box(b"cmov", b"")).build()),
        ("boxes without end", ck.box(b"free", b"") * 200_000),
    ],
)
async def test_files_without_a_usable_index_are_refused(name: str, data: bytes) -> None:
    with pytest.raises(Unindexed):
        await index(data)


def _with(kind: bytes, new: bytes) -> bytes:
    data = ck.Handmade().build()
    at = data.index(b"moov") - 4
    done: list[bool] = []

    def change(k: bytes, _: bytes) -> bytes | None:
        if k != kind or done:  # the first one is that of the pictures
            return None
        done.append(True)
        return ck.box(kind, new)

    return data[:at] + ck.rebuild(data[at:], change)


BIG = 0xFFFFFFFF


@pytest.mark.parametrize(
    ("kind", "new"),
    [
        (b"stsz", ck.table(0, 0, BIG)),  # four billion sizes that are not there
        (b"stsz", ck.table(0, BIG, BIG)),  # four billion samples of 4 GB
        (b"stsz", ck.table(0, 0, 300) + b"\xff" * 1200),
        (b"stts", ck.table(0, 1, BIG, 1)),  # four billion samples
        (b"stts", ck.table(0, 1, 300, BIG)),
        (b"stts", ck.table(0, 3, BIG, 2**31 - 1, BIG, 2**31 - 1, BIG, 2**31 - 1)),
        (b"stts", ck.table(0, 0)),
        (b"stts", ck.table(0, 1, 300, 0)),  # all at once
        (b"ctts", ck.table(0, 1, 300, 2**31 - 1)),
        (b"ctts", ck.table(0, 1, 300, 2**31)),
        (b"ctts", ck.table(0, 2, 150, 0, 150, 2**31)),
        (b"stsc", ck.table(0, 1, 1, BIG, 1)),
        (b"stsc", ck.table(0, 1, 2, 1, 1)),
        (b"stsc", ck.table(0, 1, 1, 0, 1)),
        (b"stsc", ck.table(0, 1, 1, 1, 77)),
        (b"stss", ck.table(0, 1, BIG)),
        (b"stss", ck.table(0, 0)),
        (b"stco", ck.table(0, 300) + b"\xff" * 1200),
        (b"stco", ck.table(0, BIG)),
        (b"stco", ck.table(0, 300) + bytes(1200)),
        (b"elst", ck.table(0, 1, 0, 0, 0)),  # stands still
        (b"elst", ck.table(0, BIG)),
        (b"elst", ck.table(0, 2, BIG, BIG, 0x10000, 10_000, 1000, 0x10000)),
        (b"mdhd", ck.table(0, 0, 0, 0, 0, 0)),
        (b"mdhd", ck.table(0, 0, 0, 1, 300_000, 0)),
        (b"tkhd", b""),
        (b"stsd", ck.table(0, BIG)),
        (b"stsd", b""),
        (b"dref", ck.table(0, 1) + ck.box(b"url ", ck.table(0) + b"file:///etc/passwd\0")),
    ],
)
async def test_hostile_tables_cost_nothing_and_never_leave_the_file(
    bucket: ck.LazyBucket, settings: Settings, tmp_path: Path, kind: bytes, new: bytes
) -> None:
    data = _with(kind, new)
    video = stored(bucket, tmp_path, data)
    cuts = VideoCuts(settings)
    began = time.monotonic()
    try:
        clip = await cuts.clip(
            EncryptedStore(bucket), video, 1, 3, quality="original", remove_location=False
        )
    except clips.ClipError:
        pass
    else:
        got = await body(clip)
        assert len(got) == clip.size <= len(data) + 100_000
    assert time.monotonic() - began < 20
    assert bucket.sent < 3 * len(data) + 1_000_000
    assert bucket.open == 0


async def test_a_damaged_index_ends_in_a_refusal_or_in_a_clip() -> None:
    """Bytes changed at random. Nothing but the errors that are meant to come out may."""
    data = ck.Handmade().build()
    at = data.index(b"moov") - 4
    chance = random.Random(7)  # noqa: S311
    good = 0
    for _ in range(1500):
        hurt = bytearray(data)
        for _ in range(chance.choice((1, 1, 2, 8))):
            hurt[chance.randrange(at, len(data))] = chance.choice((0, 1, 127, 128, 255))
        try:
            movie = await index(bytes(hurt))
            shots = frames.pick(movie, frames.middles(movie.length, 6), F(0))
            wanted = frames.stretches(movie.video, shots)
            if frames.affordable(movie.video, wanted):
                mp4cut.pictures(movie, wanted)
            cut = mp4cut.clip(movie, F(1), F(3), clean=True)
        except Unindexed:
            continue
        assert ((cut.offsets >= 0) & (cut.offsets + cut.sizes <= len(data))).all()
        good += 1
    assert good > 100


# --- A clip ---------------------------------------------------------------------------------------


async def test_a_clip_is_a_file_of_its_own_with_the_same_bytes() -> None:
    made = ck.Handmade()
    data = made.build()
    movie = await index(data)
    cut = mp4cut.clip(movie, F(5, 2), F(4), clean=False)
    file = cut.head + b"".join(
        data[o : o + n] for o, n in zip(cut.offsets.tolist(), cut.sizes.tolist(), strict=True)
    )
    assert (cut.start, cut.length) == (2, 2)  # from the key picture before
    assert cut.size == len(file)
    again = await index(file)
    assert again.length == 2
    offsets, sizes, _ = again.video.samples.locate(0, again.video.samples.count)
    pictures = [file[o : o + n] for o, n in zip(offsets.tolist(), sizes.tolist(), strict=True)]
    assert pictures == [made.picture(i) for i in range(60, 60 + len(pictures))]
    assert len(pictures) in (60, 61, 62)  # the last one shown may need a later one
    assert again.video.samples.sync is not None
    assert again.video.samples.sync.tolist()[:2] == [0, 30]
    # The sound begins at the same moment, to the sample.
    assert again.audio is not None
    offset = again.audio.samples.pieces(0, again.audio.samples.count)[0][0]
    assert file[offset : offset + 4] == struct.pack(">hh", 4, 0)
    assert again.audio.length == 2


async def test_a_clip_of_an_iphone_video_has_the_sound_that_every_player_can_play() -> None:
    data = ck.Handmade(spatial=True).build()
    movie = await index(data)
    assert movie.audio is not None and movie.audio.codec == b"twos" and not movie.audio.enabled
    cut = mp4cut.clip(movie, F(2), F(4), clean=False)
    assert b"apac" not in cut.head
    file = cut.head + b"".join(
        data[o : o + n] for o, n in zip(cut.offsets.tolist(), cut.sizes.tolist(), strict=True)
    )
    again = (await index(file)).audio
    assert again is not None and again.enabled  # or players would leave it silent


async def test_the_index_in_front_and_the_files_order_keep_requests_few(
    bucket: ck.LazyBucket, settings: Settings, tmp_path: Path
) -> None:
    video = stored(bucket, tmp_path, ck.Handmade().build())
    clip = await VideoCuts(settings).clip(
        EncryptedStore(bucket), video, 0, 60, quality="original", remove_location=False
    )
    file = await body(clip)
    assert (clip.start, clip.length, len(file)) == (0, 10, clip.size)
    assert bucket.requests == 2  # the index, and everything else at once
    assert (clip.mime, clip.extension) == ("video/quicktime", ".mov")


async def test_the_plan_is_what_the_clip_will_be_and_reads_the_index_only(
    bucket: ck.LazyBucket, settings: Settings, tmp_path: Path
) -> None:
    video = stored(bucket, tmp_path, ck.Handmade().build())
    cuts, store = VideoCuts(settings, at_once=1, wait_seconds=0.05), EncryptedStore(bucket)
    for start, end in ((0, 60), (2.5, 4), (9.9, 12)):
        for clean in (False, True):
            bucket.requests = 0
            plan = await cuts.plan(
                store, video, start, end, quality="original", remove_location=clean
            )
            assert plan is not None and bucket.requests == 1
            clip = await cuts.clip(
                store, video, start, end, quality="original", remove_location=clean
            )
            assert {k: getattr(clip, k) for k in vars(plan)} == vars(plan)
            assert len(await body(clip)) == plan.size


async def test_the_plan_is_refused_as_the_clip_would_be(
    bucket: ck.LazyBucket, settings: Settings, tmp_path: Path
) -> None:
    cuts, store = VideoCuts(settings, at_once=1, wait_seconds=0.05), EncryptedStore(bucket)
    odd = stored(bucket, tmp_path, ck.Handmade(codec=b"av01").build())
    for start, end, clean, error in (
        (0, 61, False, clips.TooLong),
        (5, 5, False, clips.OutsideVideo),
        (10, 11, False, clips.OutsideVideo),
        (1, 5, True, clips.LocationNotRemovable),
    ):
        with pytest.raises(error):
            await cuts.plan(store, odd, start, end, quality="original", remove_location=clean)
    # A file without an index: only reading all of it would say more, which a plan does not do.
    path = tmp_path / "clip.mkv"
    path.write_bytes(b"\x1a\x45\xdf\xa3" + bytes(5_000_000))
    unknown = ck.video(bucket.add(path, mime="video/x-matroska"))
    bucket.sent = 0
    assert await cuts.plan(store, unknown, 0, 5, quality="original", remove_location=True) is None
    assert bucket.sent < 2_000_000
    small = VideoCuts(settings, max_read=4_000_000)
    with pytest.raises(clips.TooMuch):
        await small.plan(store, unknown, 0, 5, quality="original", remove_location=True)


async def test_a_clip_without_location_has_nothing_that_was_not_asked_for(
    bucket: ck.LazyBucket, settings: Settings, tmp_path: Path
) -> None:
    note = b"\x06\x05\x20" + b"CANARY-SEI-0123+12.3456+078.9012"[:32] + b"\x80"
    odd = b"\x1e CANARY-UNIT"

    def unit(i: int) -> bytes:
        return note if i % 3 == 0 else odd if i % 3 == 1 else b"\x65" + bytes([i % 200 + 1]) * 40

    data = ck.Handmade(unit=unit).build()
    assert data.count(b"CANARY") > 100 and b"+12.3456" in data
    video = stored(bucket, tmp_path, data)
    cuts = VideoCuts(settings)
    store = EncryptedStore(bucket)
    clean = await cuts.clip(store, video, 1, 5, quality="original", remove_location=True)
    file = await body(clean)
    assert len(file) == clean.size
    assert b"CANARY" not in file and b"12.3456" not in file and b"xyz" not in file
    assert b"\x65" + bytes([33]) * 40 in file  # the pictures themselves are all there
    # One's own clip keeps the pictures as they are; the file's metadata stays out all the same.
    own = await body(await cuts.clip(store, video, 1, 5, quality="original", remove_location=False))
    assert b"CANARY-SEI" in own and b"xyz" not in own


@pytest.mark.parametrize("codec", [b"av01", b"jpeg", b"mp4v", b"CFHD", b"icod"])
async def test_no_clip_when_the_location_cannot_be_removed(
    bucket: ck.LazyBucket, settings: Settings, tmp_path: Path, codec: bytes
) -> None:
    video = stored(bucket, tmp_path, ck.Handmade(codec=codec).build())
    cuts = VideoCuts(settings)
    store = EncryptedStore(bucket)
    with pytest.raises(clips.LocationNotRemovable) as refused:
        await cuts.clip(store, video, 1, 5, quality="original", remove_location=True)
    assert refused.value.code == "location_not_removable"
    await body(await cuts.clip(store, video, 1, 5, quality="original", remove_location=False))


def test_user_data_in_pictures_becomes_filler_of_the_same_length() -> None:
    config = ck.box(b"avcC", b"\1d\0\x1f\xff\xe0\0")
    stsd = ck.full(b"stsd", ck.table(1), ck.box(b"avc1", bytes(78) + config))
    cleaner = mp4cut.SeiCleaner(stsd)

    def sample(unit: bytes) -> bytes:
        return len(unit).to_bytes(4, "big") + unit + b"\0\0\0\2\x65\x88"

    for length in [*range(1, 700), 5000]:
        note = b"\x06" + (b"\x05" + b"\xff" * (length // 255) + bytes([length % 255]))
        note += b"G" * length + b"\x80"
        out = cleaner.clean(sample(note))
        assert len(out) == len(sample(note)) and out.count(b"G") <= 1  # a length can be one
        assert out.endswith(b"\0\0\0\2\x65\x88")
        assert mp4cut._sei_is_known(out[5 : 4 + len(note)]), length
    # Captions, recovery points and the like stay.
    for known in (b"\x06\x06\x01\x80\x80", b"\x06\x04\x04\xb5\x00\x31G\x80"):
        assert cleaner.clean(sample(known)) == sample(known)
    # Another company's data, a length that lies, and a unit of no known kind do not.
    for other in (b"\x06\x04\x04\xb5\x00\x99G\x80", b"\x06\x06\x99GGG", b"\x00GGG", b"\x06"):
        assert b"G" not in cleaner.clean(sample(other))
    with pytest.raises(Unindexed):
        cleaner.clean(b"\0\0\xff\xff\x65")


def test_text_in_a_decoder_configuration_goes() -> None:
    unit = b"\x40\x01abc"
    sets = b"\xa0\x00\x01" + len(unit).to_bytes(2, "big") + unit
    note = b"\x27\x00\x01\x00\x06CANARY"
    config = b"\x01" + bytes(20) + b"\x03" + b"\x02" + note + sets
    entry = ck.box(b"hvc1", bytes(78) + ck.box(b"hvcC", config) + ck.box(b"vndr", b"CANARY"))
    clean = mp4cut.clean_description(ck.full(b"stsd", ck.table(1), entry))
    assert b"CANARY" not in clean
    assert b"\x03\x01" + sets in clean


# --- What was asked for ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("start", "end", "error"),
    [
        (0, 61, clips.TooLong),
        (5, 5, clips.OutsideVideo),
        (5, 4, clips.OutsideVideo),
        (-1, 4, clips.OutsideVideo),
        (10, 12, clips.OutsideVideo),
        (float("nan"), 4, clips.OutsideVideo),
        (0, float("inf"), clips.OutsideVideo),
    ],
)
async def test_times_outside_the_video(
    bucket: ck.LazyBucket,
    settings: Settings,
    tmp_path: Path,
    start: float,
    end: float,
    error: type[clips.ClipError],
) -> None:
    video = stored(bucket, tmp_path, ck.Handmade().build())
    with pytest.raises(error):
        await VideoCuts(settings).clip(
            EncryptedStore(bucket), video, start, end, quality="original", remove_location=False
        )
    assert bucket.requests <= 1


async def test_more_than_a_call_may_read_is_refused_before_reading(
    bucket: ck.LazyBucket, settings: Settings, tmp_path: Path
) -> None:
    big = ck.Handmade(unit=lambda i: b"\x65" + bytes(20_000), sound=False).build()
    video = stored(bucket, tmp_path, big)
    cuts = VideoCuts(settings, max_read=3_000_000)
    store = EncryptedStore(bucket)
    with pytest.raises(clips.TooMuch) as refused:
        await cuts.clip(store, video, 0, 10, quality="original", remove_location=False)
    seconds = refused.value.seconds
    assert seconds is not None and 1 <= seconds < 10
    assert bucket.sent < 2_500_000
    clip = await cuts.clip(store, video, 0, seconds - 1, quality="original", remove_location=False)
    assert len(await body(clip)) == clip.size


async def test_a_clip_in_too_many_pieces_is_refused(
    bucket: ck.LazyBucket, settings: Settings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(ranges, "GAP", 0)
    monkeypatch.setattr(ranges, "PART", 1000)
    video = stored(bucket, tmp_path, ck.Handmade().build())
    with pytest.raises(clips.TooMuch):
        await VideoCuts(settings).clip(
            EncryptedStore(bucket), video, 0, 10, quality="original", remove_location=False
        )
    assert bucket.requests == 1


async def test_a_bucket_that_is_too_slow(
    bucket: ck.LazyBucket, settings: Settings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(clips, "CALL_TIMEOUT", 0.05)
    video = stored(bucket, tmp_path, ck.Handmade().build())
    cuts, store = VideoCuts(settings, at_once=1, wait_seconds=0.05), EncryptedStore(bucket)
    bucket.delay = 5
    for _ in range(2):
        with pytest.raises(clips.TooMuch):
            await cuts.clip(store, video, 0, 5, quality="original", remove_location=False)
        with pytest.raises(clips.TooMuch):
            await cuts.contact_sheet(store, video, max_bytes=100_000)


async def test_which_file_is_used(bucket: ck.LazyBucket, tmp_path: Path) -> None:
    path = tmp_path / "x.mov"
    path.write_bytes(b"x")
    original, preview = bucket.add(path), bucket.add(path, "video")
    both = ck.video(original, preview)
    assert both.for_pictures() == (preview, "preview")
    assert both.for_clip("original") == (original, "original")
    assert both.for_clip("preview") == (preview, "preview")
    waiting = ck.video(original, final=False)
    assert waiting.for_pictures() == (original, "original")
    with pytest.raises(clips.NotReady):
        waiting.for_clip("preview")
    assert ck.video(original).for_clip("preview") == (original, "original")
    raw = ck.video(original, mime="video/x-canon-crm")
    with pytest.raises(clips.CannotDecode):
        raw.for_pictures()


# --- Turns, cancelling, errors --------------------------------------------------------------------


async def test_two_at_once_and_the_third_waits_or_is_refused(
    bucket: ck.LazyBucket, settings: Settings, tmp_path: Path
) -> None:
    video = stored(bucket, tmp_path, ck.Handmade().build())
    cuts = VideoCuts(settings, wait_seconds=0.05)
    store = EncryptedStore(bucket)

    async def one() -> Clip:
        return await cuts.clip(store, video, 0, 5, quality="original", remove_location=False)

    first, second = await one(), await one()
    with pytest.raises(clips.Busy):
        await one()
    await first.body.aclose()  # not read to its end
    third = await one()
    assert len(await body(third)) == third.size
    fourth = await one()  # reading to the end gave the turn back
    for clip in (second, fourth):
        await clip.body.aclose()
        await clip.body.aclose()
    assert bucket.open == 0


async def test_a_clip_that_nobody_fetches_gives_its_turn_back(
    bucket: ck.LazyBucket, settings: Settings, tmp_path: Path
) -> None:
    video = stored(bucket, tmp_path, ck.Handmade().build())
    cuts = VideoCuts(settings, at_once=1, wait_seconds=5, clip_lifetime=0.05)
    store = EncryptedStore(bucket)
    left = await cuts.clip(store, video, 0, 5, quality="original", remove_location=False)
    again = await cuts.clip(store, video, 0, 5, quality="original", remove_location=False)
    await again.body.aclose()
    with pytest.raises(clips.Expired):
        await body(left)


async def test_a_client_that_goes_away_gives_the_turn_back(
    bucket: ck.LazyBucket, settings: Settings, tmp_path: Path
) -> None:
    video = stored(bucket, tmp_path, ck.Handmade().build())
    cuts = VideoCuts(settings, at_once=1, wait_seconds=0.05)

    async def gone(message: MutableMapping[str, Any]) -> None:
        if message["type"] == "http.response.body":
            raise OSError("the client is gone")

    for _ in range(2):
        clip = await cuts.clip(
            EncryptedStore(bucket), video, 0, 5, quality="original", remove_location=False
        )
        response = DecryptedStream(clip.body, clip.body, status_code=200, headers={})
        with pytest.raises(OSError, match="gone"):
            await response.stream_response(gone)
        assert bucket.open == 0


async def test_cancelled_halfway_stops_reading_and_frees_the_turn(
    bucket: ck.LazyBucket, settings: Settings, tmp_path: Path
) -> None:
    video = stored(bucket, tmp_path, ck.Handmade().build())
    cuts = VideoCuts(settings, at_once=1, wait_seconds=0.05)
    store = EncryptedStore(bucket)

    async def whole() -> None:
        await body(await cuts.clip(store, video, 0, 5, quality="original", remove_location=False))

    for passed in (0, 1):  # while the index is read, and while the pictures are
        bucket.gate, bucket.requests = asyncio.Event(), 0
        task = asyncio.create_task(whole())
        for want in range(1, passed + 2):
            while bucket.requests < want:  # noqa: ASYNC110
                await asyncio.sleep(0.005)
            if want <= passed:
                bucket.gate.set()
                bucket.gate = asyncio.Event()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert bucket.open == 0
    bucket.gate = None
    await whole()


async def test_errors_of_the_bucket_come_through_and_free_the_turn(
    bucket: ck.LazyBucket, settings: Settings, tmp_path: Path
) -> None:
    video = stored(bucket, tmp_path, ck.Handmade().build())
    cuts = VideoCuts(settings, at_once=1, wait_seconds=0.05)
    store = EncryptedStore(bucket)
    calls = 0
    get = bucket.get

    async def missing(key: str, **kw: object) -> AsyncIterator[bytes]:
        nonlocal calls
        calls += 1
        if calls > 1:
            raise NotFound(key)
        return await get(key, **kw)  # type: ignore[arg-type]

    bucket.get = missing  # type: ignore[method-assign,assignment]
    for _ in range(2):  # before the clip is handed out, so it is an answer and not half a file
        calls = 0
        with pytest.raises(NotFound):
            await cuts.clip(store, video, 0, 5, quality="original", remove_location=False)


# --- Reading --------------------------------------------------------------------------------------


class Memory:
    def __init__(self, data: bytes) -> None:
        self.data, self.size = data, len(data)
        self.active = self.most = 0
        self.calls: list[tuple[int, int]] = []

    def cost(self, offset: int, length: int) -> int:
        return length

    async def read(self, offset: int, length: int) -> bytes:
        self.calls.append((offset, length))
        self.active += 1
        self.most = max(self.most, self.active)
        await asyncio.sleep(0)
        self.active -= 1
        return self.data[offset : offset + length]


async def test_pieces_come_in_order_with_few_requests(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ranges, "PART", 1000)
    monkeypatch.setattr(ranges, "GAP", 100)
    data = np.random.default_rng(1).bytes(20_000)
    pieces = [(0, 10), (10, 20), (100, 50), (5000, 3500), (8600, 5), (8700, 0), (19_000, 1000)]
    offsets, sizes = ints([p[0] for p in pieces]), ints([p[1] for p in pieces])
    for whole in (False, True):
        reader = Memory(data)
        got = [p async for p in ranges.stream(reader, ranges.plan(offsets, sizes, whole=whole))]
        assert b"".join(got) == b"".join(data[o : o + n] for o, n in pieces)
        assert reader.most > 1
        if whole:
            assert [len(p) for p in got] == [10, 20, 50, 3500, 5, 1000]
        else:
            assert max(length for _, length in reader.calls) <= 1000
            assert len(reader.calls) == 6


async def test_the_budget_counts_ciphertext_and_is_never_passed(
    bucket: ck.LazyBucket, tmp_path: Path
) -> None:
    path = tmp_path / "x"
    path.write_bytes(os.urandom(500_000))
    source = bucket.add(path)
    budget = ranges.Budget(200_000)
    reader = ranges.BucketReader(EncryptedStore(bucket), source.target, source.kek, budget)
    assert await reader.read(70_000, 50_000) == path.read_bytes()[70_000:120_000]
    assert budget.spent == bucket.sent and budget.requests == bucket.requests == 1
    with pytest.raises(ranges.OverBudget):
        await reader.read(0, 300_000)
    assert bucket.requests == 1


# --- Sheets ---------------------------------------------------------------------------------------


def test_the_grid_makes_the_pictures_as_large_as_it_can() -> None:
    wide = frames.layout(16, 1280, 720, 1500)
    assert (wide.columns, wide.rows) == (3, 6) and max(wide.sheet) <= 1500
    tall = frames.layout(4, 720, 1280, 1500)
    assert max(tall.sheet) <= 1500 and tall.columns >= tall.rows
    small = frames.layout(1, 320, 240, 1500)
    assert small.sheet == (320, 240)
    for count in range(1, 65):
        for width, height in ((4096, 16), (16, 4096), (1920, 1080)):
            grid = frames.layout(count, width, height, 256)
            assert max(grid.sheet) <= 256 and grid.columns * grid.rows >= count


def test_times_are_printed_so_that_the_picture_is_on_then() -> None:
    assert frames.clock(F(0), 2) == "0:00.00"
    assert frames.clock(F(1001, 30), 2) == "0:33.37"
    assert frames.clock(F(3723) + F(45, 100), 2) == "1:02:03.45"
    assert frames.clock(F(59999, 1000), 2) == "1:00.00"


def test_the_label_is_in_the_corner_of_its_picture() -> None:
    grid = frames.Layout(2, 1, 100, 60)
    grey = bytes([90]) * (100 * 60 * 3)
    rows = frames.draw([grey, grey], [F(0), F(5)], grid)
    sheet = np.frombuffer(rows, dtype=np.uint8).reshape(60, 204, 3)
    for x in (0, 104):
        assert (sheet[:40, x : x + 100] == 90).all()
        corner = sheet[-9:, x : x + 30]
        assert (corner == 255).any() and (corner == 0).any()
    assert (sheet[:, 100:104] == 0).all()
