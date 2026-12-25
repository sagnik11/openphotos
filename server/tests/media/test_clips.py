"""Clips and pictures out of videos that ffmpeg made, compared with what ffmpeg makes of the whole
file. ``test_clips_units.py`` has what can be tested without ffmpeg."""

import asyncio
import os
import re
import sys
import threading
import time
import uuid
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import clipkit as ck
import numpy as np
import pytest
import videokit as vk

from openphotos.config import Settings
from openphotos.crypto.store import EncryptedStore
from openphotos.media import clips, sandbox
from openphotos.media.clips import Clip, Sheet, Video, VideoCuts
from openphotos.media.extract import extract_metadata
from openphotos.media.ffmpeg import TONEMAP

pytestmark = pytest.mark.anyio

SECONDS = 12
W, H = 320, 240
PICTURES = ["-f", "lavfi", "-i", f"testsrc2=size={W}x{H}:rate=30:duration={SECONDS}"]
# Another pitch at every moment, so that it can be told when a piece of it was.
CHIRP = "aevalsrc='0.5*sin(2*PI*(200+80*t)*t)':s=48000"
SOUND = ["-f", "lavfi", "-i", f"{CHIRP}:d={SECONDS}"]
X264 = ["-c:v", "libx264", "-preset", "veryfast", "-pix_fmt", "yuv420p", "-g", "30"]
AAC = ["-c:a", "aac", "-b:a", "96k"]
POSITION = "+12.3456+078.9012/"


@pytest.fixture(scope="module")
def made(tmp_path_factory: pytest.TempPathFactory) -> Callable[[str], Path]:
    """The videos by name, each made when it is first asked for."""
    vk.require_ffmpeg()
    folder = tmp_path_factory.mktemp("clips")
    done: dict[str, Path] = {}

    def make(name: str, file: str, *args: str | Path) -> Path:
        return vk.make(folder, f"{name}-{file}", *args)

    def build(name: str) -> Path:  # noqa: PLR0911
        both = [*PICTURES, *SOUND]
        if name == "front":
            return make(name, "a.mp4", *both, *X264, *AAC, "-movflags", "+faststart")
        if name == "back":
            return make(name, "a.mov", *both, *X264, "-c:a", "pcm_s16le")
        if name == "rate":  # some pictures stay on for a long time
            chosen = ["-vf", "select='lt(mod(n,17),6)'", "-fps_mode", "vfr"]
            return make(name, "a.mp4", *both, *chosen, *X264, *AAC)
        if name == "rotated":
            return make(name, "a.mov", "-display_rotation", "90", "-i", get("back"), "-c", "copy")
        if name == "hevc":  # groups that lean on the one before
            x265 = ["-c:v", "libx265", "-preset", "ultrafast", "-tag:v", "hvc1", "-pix_fmt"]
            keys = "log-level=error:keyint=30:min-keyint=30:open-gop=1:bframes=3"
            return make(name, "a.mov", *both, *x265, "yuv420p", "-x265-params", keys, *AAC)
        if name == "ten bits":
            x265 = ["-c:v", "libx265", "-preset", "ultrafast", "-tag:v", "hvc1", "-pix_fmt"]
            keys = "log-level=error:keyint=30:min-keyint=30"
            return make(name, "a.mov", *both, *x265, "yuv420p10le", "-x265-params", keys, *AAC)
        if name == "hdr":
            colours = "setparams=color_primaries=bt2020:color_trc=smpte2084:colorspace=bt2020nc"
            tags = ["-color_primaries", "bt2020", "-color_trc", "smpte2084"]
            return make(
                name, "a.mp4", *both, "-vf", f"{colours},format=yuv420p10le", "-c:v", "libx264",
                "-preset", "veryfast", "-g", "30", *tags, "-colorspace", "bt2020nc", *AAC,
            )  # fmt: skip
        if name == "silent":
            return make(name, "a.mp4", *PICTURES, *X264, "-an")
        if name == "edited":  # begins between two key pictures: an edit list hides the first ones
            return make(name, "a.mp4", "-ss", "1.7", "-i", get("front"), "-c", "copy")
        if name == "few keys":
            keys = ["-x264-params", "keyint=300:min-keyint=300:scenecut=0"]
            return make(name, "a.mp4", *both, *X264, *keys, *AAC)
        if name == "short":
            return make(name, "a.mp4", *both, *X264, *AAC, "-t", "1")
        if name == "prores":
            codec = ["-c:v", "prores_ks", "-profile:v", "0", "-c:a", "pcm_s24le"]
            return make(name, "a.mov", *both, *codec)
        if name == "fragments":
            flags = ["-movflags", "frag_keyframe+empty_moov"]
            return make(name, "a.mp4", *both, *X264, *AAC, *flags)
        if name == "matroska":
            return make(name, "a.mkv", *both, *X264, *AAC)
        if name == "transport":
            return make(name, "a.mts", *both, *X264, "-c:a", "ac3")
        if name == "camcorder":
            return make(name, "a.avi", *both, "-c:v", "mpeg4", "-g", "30", "-c:a", "pcm_s16le")
        raise KeyError(name)

    def get(name: str) -> Path:
        if name not in done:
            done[name] = build(name)
        return done[name]

    return get


INDEXED = (
    "front", "back", "rate", "rotated", "hevc", "ten bits", "hdr", "silent", "edited", "few keys",
    "prores",
)  # fmt: skip
WHOLE = ("fragments", "matroska", "transport", "camcorder")
MIMES = {
    ".mp4": "video/mp4", ".mov": "video/quicktime", ".mkv": "video/x-matroska",
    ".mts": "video/mp2t", ".avi": "video/x-msvideo",
}  # fmt: skip


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(scratch_dir=tmp_path / "scratch")


@pytest.fixture
def bucket() -> ck.LazyBucket:
    return ck.LazyBucket()


@pytest.fixture
def rows(monkeypatch: pytest.MonkeyPatch) -> list[np.ndarray]:
    """The pixels of each sheet before they are made into a WebP."""
    seen: list[np.ndarray] = []

    async def fitted(rgb: bytes, *args: Any, **kw: Any) -> tuple[int, bytes]:
        seen.append(np.frombuffer(rgb, dtype=np.uint8).reshape(kw["height"], kw["width"], 3))
        return await sandbox.fitted(rgb, *args, **kw)

    monkeypatch.setattr(clips, "fitted", fitted)
    return seen


def stored(bucket: ck.LazyBucket, path: Path) -> Video:
    return ck.video(bucket.add(path, mime=MIMES[path.suffix]))


def nothing_left(settings: Settings) -> None:
    assert settings.scratch_dir is not None
    assert not settings.scratch_dir.exists() or not list(settings.scratch_dir.iterdir())


async def saved(clip: Clip, folder: Path) -> Path:
    path = folder / f"{uuid.uuid4().hex}{clip.extension}"
    path.write_bytes(b"".join([piece async for piece in clip.body]))
    assert path.stat().st_size == clip.size
    return path


def closest(picture: np.ndarray, whole: ck.Whole) -> tuple[int, float]:
    """Which picture of the whole video this is, and how far it is from it (0 to 255)."""
    top = slice(0, whole.pixels.shape[1] * 3 // 4)  # without the time in the corner
    away = np.abs(whole.pixels[:, top].astype(np.int16) - picture[None, top].astype(np.int16))
    means = away.mean(axis=(1, 2, 3))
    return int(np.argmin(means)), float(means.min())


def compare(sheet: Sheet, rows: np.ndarray, whole: ck.Whole, *, late: float = 0.002) -> None:
    assert max(rows.shape) <= 1500
    cells = ck.cells(rows, sheet.columns, len(sheet.times))
    for picture, printed in zip(cells, sheet.times, strict=True):
        which, away = closest(picture, whole)
        assert away < 1.0, (printed, which, away)
        assert abs(whole.times[which] - printed) <= late, (printed, whole.times[which])


@pytest.mark.parametrize("name", INDEXED + WHOLE)
async def test_pictures_are_those_of_the_whole_file(
    bucket: ck.LazyBucket, settings: Settings, rows: list[np.ndarray],
    made: Callable[[str], Path], name: str,
) -> None:  # fmt: skip
    path = made(name)
    upright = (H, W) if name == "rotated" else (W, H)
    whole = ck.whole(path, *upright, chain=TONEMAP if name == "hdr" else None)
    video, cuts, store = stored(bucket, path), VideoCuts(settings), EncryptedStore(bucket)
    late = 0.04 if name in WHOLE else 0.002

    sheet = await cuts.contact_sheet(store, video, max_bytes=100_000, count=6)
    compare(sheet, rows[-1], whole, late=late)
    assert abs(sheet.length - whole.length) < 0.1
    assert len(sheet.picture) <= 100_000 and sheet.picture[8:12] == b"WEBP"
    step = sheet.length / 6
    assert len(sheet.times) == 6 or name == "few keys"
    for i, printed in enumerate(sheet.times):
        if name != "few keys":
            assert abs(printed - step * (i + 0.5)) <= step / 4 + 0.6, sheet.times

    close = await cuts.frames(store, video, 3.21, 4.5, count=5, max_bytes=60_000, jpeg=True)
    compare(close, rows[-1], whole, late=late)
    assert close.picture[:3] == b"\xff\xd8\xff" and close.mime == "image/jpeg"
    for asked, printed in zip(np.linspace(3.21, 4.5, 5), close.times, strict=False):
        if name != "rate":
            assert asked - 0.05 - late <= printed <= asked + 0.001 + late
    assert (bucket.open, sheet.quality) == (0, "original")
    nothing_left(settings)


@pytest.mark.parametrize("name", INDEXED + WHOLE)
async def test_a_clip_is_the_same_film(
    bucket: ck.LazyBucket, settings: Settings, tmp_path: Path,
    made: Callable[[str], Path], name: str, capsys: pytest.CaptureFixture[str],
) -> None:  # fmt: skip
    path = made(name)
    upright = (H, W) if name == "rotated" else (W, H)
    video, cuts, store = stored(bucket, path), VideoCuts(settings), EncryptedStore(bucket)
    clip = await cuts.clip(store, video, 5.4, 8.1, quality="original", remove_location=False)
    lead = 5.4 - clip.start
    assert -0.01 <= lead <= (10.1 if name == "few keys" else 1.1)
    assert abs(clip.start + clip.length - 8.1) < 0.02
    file = await saved(clip, tmp_path)
    nothing_left(settings)

    whole, part = ck.whole(path, *upright), ck.whole(file, *upright)
    late = 0.04 if name in WHOLE else 0.002
    assert abs(part.length - clip.length) < 0.05
    for i in range(0, len(part.times), 7):
        which, away = closest(part.pixels[i], whole)
        assert away < 0.6, (part.times[i], away)
        assert abs(whole.times[which] - clip.start - part.times[i]) <= late
    expected = sum(clip.start - 0.001 <= t < 8.099 for t in whole.times)
    assert abs(len(part.times) - expected) <= (2 if name in WHOLE else 0)

    streams = vk.ffprobe(file)["streams"]
    assert [s["codec_type"] for s in streams] == ["video", "audio"][: 1 if name == "silent" else 2]
    if name != "silent":
        lag = _lag(ck.sound(path), ck.sound(file), clip.start)
        with capsys.disabled():
            print(f"[sound of {name}: {lag * 1000:+.1f} ms]", end="")
        # ffmpeg packs the sound of some files a little late. Nobody hears less than 60 ms.
        assert abs(lag) <= (0.06 if name in WHOLE else 0.003)


def _lag(whole: np.ndarray, part: np.ndarray, start: float) -> float:
    """How much later the sound of the clip is than it should be, in seconds."""
    at, size, most = int(start * 48000), 24_000, 9_600
    piece = part[48_000 : 48_000 + size].astype(float)
    best = max(
        range(-most, most, 24),
        key=lambda d: float(np.dot(piece, whole[at + 48_000 - d : at + 48_000 - d + size])),
    )
    return best / 48000


async def test_from_the_beginning_past_the_end_and_a_video_of_one_second(
    bucket: ck.LazyBucket, settings: Settings, tmp_path: Path, rows: list[np.ndarray],
    made: Callable[[str], Path],
) -> None:  # fmt: skip
    cuts, store = VideoCuts(settings), EncryptedStore(bucket)
    path = made("front")
    whole, video = ck.whole(path, W, H), stored(bucket, path)
    begin = await cuts.clip(store, video, 0, 0.5, quality="original", remove_location=False)
    assert (begin.start, begin.length) == (0, 0.5)
    assert len(ck.whole(await saved(begin, tmp_path), W, H).times) == 15
    end = await cuts.clip(store, video, 11.5, 60, quality="original", remove_location=False)
    assert end.start == 11 and abs(end.length - 1) < 0.05
    last = ck.whole(await saved(end, tmp_path), W, H)
    assert closest(last.pixels[-1], whole)[0] == len(whole.times) - 1
    edges = await cuts.frames(store, video, 0, 99, count=2, max_bytes=80_000)
    compare(edges, rows[-1], whole)
    assert edges.times[0] == 0 and edges.times[-1] > 11.9
    with pytest.raises(clips.OutsideVideo):
        await cuts.frames(store, video, 12.5, 13, count=2, max_bytes=80_000)

    path = made("short")
    whole, video = ck.whole(path, W, H), stored(bucket, path)
    sheet = await cuts.contact_sheet(store, video, max_bytes=100_000)
    compare(sheet, rows[-1], whole)
    assert 4 <= len(sheet.times) <= 16
    one = await cuts.clip(store, video, 0.2, 5, quality="original", remove_location=False)
    assert one.start == 0
    assert len(ck.whole(await saved(one, tmp_path), W, H).times) == 30


async def test_one_moment_and_as_many_as_there_are(
    bucket: ck.LazyBucket, settings: Settings, rows: list[np.ndarray], made: Callable[[str], Path]
) -> None:
    path = made("hevc")
    whole, video = ck.whole(path, W, H), stored(bucket, path)
    cuts, store = VideoCuts(settings), EncryptedStore(bucket)
    one = await cuts.frames(store, video, 6.5, 6.5, count=1, max_bytes=50_000)
    compare(one, rows[-1], whole)
    assert one.times == [6.5] and (one.width, one.height) == (W, H)
    # Asked for a time that a sheet gave, the same picture comes back.
    again = await cuts.frames(store, video, one.times[0], one.times[0], count=1, max_bytes=50_000)
    assert again.times == one.times
    many = await cuts.frames(store, video, 6.5, 7, count=64, max_bytes=100_000)
    assert len(many.times) == 16  # there are no more
    assert len(many.picture) <= 100_000


# --- Without a position ---------------------------------------------------------------------------


def _with_positions(made: Callable[[str], Path], folder: Path) -> Path:
    """A MOV that says where it was taken in every place we know of: ``udta``, Apple's keys, a timed
    metadata track, and user data in the pictures."""
    note = folder / "note.raw"
    note.write_bytes((POSITION.encode() + b" ") * (48_000 * 2 * SECONDS // 19))
    sei = "h264_metadata=sei_user_data=086f3693-b7b3-4f2c-9653-21492feee5b8+" + POSITION[1:]
    out = vk.make(
        folder, "position.mov", "-i", made("back"), "-f", "s16le", "-ar", "48000", "-ac", "1", "-i",
        note, "-map", "0:v", "-map", "0:a", "-map", "1:a", "-c:v", "copy", "-c:a", "pcm_s16le",
        "-bsf:v", sei, "-metadata", f"location={POSITION}", "-metadata",
        f"com.apple.quicktime.location.ISO6709={POSITION}", "-movflags", "use_metadata_tags",
    )  # fmt: skip
    # ffmpeg writes no such track: it is made as sound and gets its real kind here.
    data = bytearray(out.read_bytes())
    sowt = data.rindex(b"sowt")
    data[sowt : sowt + 4] = b"mebx"
    handler = data.rindex(b"soun")
    data[handler : handler + 4] = b"meta"
    plain = vk.make(folder, "udta.mov", "-i", made("back"), "-c", "copy", "-metadata",
                    f"location={POSITION}")  # fmt: skip
    assert b"\xa9xyz" in plain.read_bytes()
    udta = ck.box(b"udta", ck.box(b"\xa9xyz", b"\x00\x12\x15\xc7" + POSITION.encode()))
    moov = data.rindex(b"moov") - 4
    assert moov + int.from_bytes(data[moov : moov + 4], "big") == len(data)
    data[moov : moov + 4] = (len(data) - moov + len(udta)).to_bytes(4, "big")
    out.write_bytes(bytes(data) + udta)
    return out


async def _metadata(data: bytes) -> Any:
    async def read(offset: int, length: int) -> bytes:
        return data[offset : offset + length]

    return await extract_metadata(read, len(data))


async def test_no_position_in_a_clip(
    bucket: ck.LazyBucket, settings: Settings, tmp_path: Path, made: Callable[[str], Path]
) -> None:
    path = _with_positions(made, tmp_path)
    needle = re.compile(rb"12\.3456|078\.9012")
    source = path.read_bytes()
    assert len(needle.findall(source)) > 1000
    assert (await _metadata(source)).gps is not None
    video, cuts, store = stored(bucket, path), VideoCuts(settings), EncryptedStore(bucket)
    clip = await cuts.clip(store, video, 2, 8, quality="original", remove_location=True)
    file = await saved(clip, tmp_path)
    cleaned = file.read_bytes()
    assert not needle.search(cleaned)
    assert (await _metadata(cleaned)).gps is None
    doc = vk.ffprobe(file)
    assert [s["codec_type"] for s in doc["streams"]] == ["video", "audio"]
    tags = [doc["format"].get("tags", {}), *(s.get("tags", {}) for s in doc["streams"])]
    assert not any("location" in key.lower() for each in tags for key in each)
    # It still plays, and shows the same.
    whole, part = ck.whole(path, W, H), ck.whole(file, W, H)
    assert len(part.times) == 180
    assert closest(part.pixels[100], whole) == (160, 0.0)
    # One's own: the pictures as they are, but nothing of the file around them.
    own = (await saved(
        await cuts.clip(store, video, 2, 8, quality="original", remove_location=False), tmp_path
    )).read_bytes()  # fmt: skip
    assert len(needle.findall(own)) <= 2 * 181 and b"xyz" not in own


@pytest.mark.parametrize("name", ["hevc", "prores", "matroska", "transport"])
async def test_other_kinds_play_after_cleaning(
    bucket: ck.LazyBucket, settings: Settings, tmp_path: Path, made: Callable[[str], Path],
    name: str,
) -> None:  # fmt: skip
    path = made(name)
    video, cuts, store = stored(bucket, path), VideoCuts(settings), EncryptedStore(bucket)
    clip = await cuts.clip(store, video, 5.4, 8.1, quality="original", remove_location=True)
    file = await saved(clip, tmp_path)
    assert b"x264" not in file.read_bytes() and b"x265" not in file.read_bytes()
    whole, part = ck.whole(path, W, H), ck.whole(file, W, H)
    assert closest(part.pixels[40], whole)[1] < 0.6
    assert len(vk.ffprobe(file)["streams"]) == 2


async def test_a_kind_that_cannot_be_cleaned_is_refused(
    bucket: ck.LazyBucket, settings: Settings, made: Callable[[str], Path]
) -> None:
    video, cuts = stored(bucket, made("camcorder")), VideoCuts(settings)
    with pytest.raises(clips.LocationNotRemovable):
        await cuts.clip(
            EncryptedStore(bucket), video, 1, 2, quality="original", remove_location=True
        )
    nothing_left(settings)


# --- Damage, cancelling, turns --------------------------------------------------------------------


async def test_what_cannot_be_decoded(
    bucket: ck.LazyBucket, settings: Settings, tmp_path: Path, made: Callable[[str], Path]
) -> None:
    cuts, store = VideoCuts(settings), EncryptedStore(bucket)
    unknown = tmp_path / "unknown.mp4"
    unknown.write_bytes(vk.without_decoder(made("front")))
    text = tmp_path / "text.mp4"
    text.write_bytes(b"not a video " * 1000)
    data = bytearray(made("front").read_bytes())
    mdat = data.index(b"mdat")
    data[mdat + 4 :] = os.urandom(len(data) - mdat - 4)
    noise = tmp_path / "noise.mp4"
    noise.write_bytes(data)
    for path in (unknown, text, noise):
        with pytest.raises(clips.CannotDecode):
            await cuts.contact_sheet(store, stored(bucket, path), max_bytes=100_000)
    nothing_left(settings)


async def test_a_hole_in_the_pictures_spares_the_others(
    bucket: ck.LazyBucket, settings: Settings, tmp_path: Path, made: Callable[[str], Path]
) -> None:
    data = bytearray(made("front").read_bytes())
    half = len(data) // 2
    data[half : half + 30_000] = os.urandom(30_000)
    path = tmp_path / "hurt.mp4"
    path.write_bytes(data)
    sheet = await VideoCuts(settings).contact_sheet(
        EncryptedStore(bucket), stored(bucket, path), max_bytes=100_000, count=8
    )
    assert len(sheet.times) >= 4


async def _children() -> list[str]:
    def look() -> list[str]:
        out: list[str] = []
        for entry in Path("/proc").iterdir():
            if entry.name.isdigit():
                try:
                    line = (entry / "cmdline").read_bytes()
                except OSError:
                    continue
                if b"pipe:0" in line or b"packed." in line:
                    out.append(line.decode("latin-1"))
        return out

    return await asyncio.to_thread(look)


@pytest.mark.skipif(sys.platform != "linux", reason="reads /proc")
@pytest.mark.parametrize("name", ["front", "matroska"])
async def test_cancelled_halfway_nothing_is_left(
    bucket: ck.LazyBucket, settings: Settings, made: Callable[[str], Path], name: str
) -> None:
    video, store = stored(bucket, made(name)), EncryptedStore(bucket)
    cuts = VideoCuts(settings, at_once=1, wait_seconds=0.1)
    began = time.monotonic()
    await cuts.contact_sheet(store, video, max_bytes=100_000)
    full = time.monotonic() - began
    for part in (0.1, 0.3, 0.5, 0.7, 0.9):
        task = asyncio.create_task(cuts.contact_sheet(store, video, max_bytes=100_000))
        await asyncio.sleep(full * part)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert await _children() == []
        assert bucket.open == 0
        nothing_left(settings)
    clip = await cuts.clip(store, video, 1, 9, quality="original", remove_location=False)
    await anext(clip.body)
    with pytest.raises(clips.Busy):
        await cuts.contact_sheet(store, video, max_bytes=100_000)
    await clip.body.aclose()
    assert bucket.open == 0
    nothing_left(settings)
    await cuts.contact_sheet(store, video, max_bytes=100_000)


async def test_two_at_once_and_a_third(
    bucket: ck.LazyBucket, settings: Settings, made: Callable[[str], Path]
) -> None:
    video, store = stored(bucket, made("front")), EncryptedStore(bucket)
    patient, hasty = VideoCuts(settings, wait_seconds=60), VideoCuts(settings, wait_seconds=0)
    all_three = [patient.contact_sheet(store, video, max_bytes=100_000) for _ in range(3)]
    assert len({s.picture for s in await asyncio.gather(*all_three)}) == 1
    results = await asyncio.gather(
        *[hasty.contact_sheet(store, video, max_bytes=100_000) for _ in range(3)],
        return_exceptions=True,
    )
    assert sorted(type(r).__name__ for r in results) == ["Busy", "Sheet", "Sheet"]


async def test_no_room_to_pack(
    bucket: ck.LazyBucket, settings: Settings, made: Callable[[str], Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    from openphotos.jobs import scratch

    monkeypatch.setattr(scratch, "_usable", lambda _: 1_000_000)
    video = stored(bucket, made("matroska"))
    with pytest.raises(clips.NoRoom):
        await VideoCuts(settings).contact_sheet(EncryptedStore(bucket), video, max_bytes=100_000)
    assert bucket.sent < 3_000_000


async def test_a_file_without_index_that_is_too_large(
    bucket: ck.LazyBucket, settings: Settings, made: Callable[[str], Path]
) -> None:
    video = stored(bucket, made("matroska"))
    with pytest.raises(clips.TooMuch):
        await VideoCuts(settings, max_read=100_000).clip(
            EncryptedStore(bucket), video, 1, 2, quality="original", remove_location=False
        )
    assert bucket.sent <= 100_000


# --- Large files, and what it all costs -----------------------------------------------------------


@dataclass
class Meter:
    """The most memory the tools take together, and this process on top of what it had."""

    tools: int = 0
    server: int = 0
    _stop: threading.Event = field(default_factory=threading.Event)

    def __enter__(self) -> "Meter":
        self._first = self._own()
        self._thread = threading.Thread(target=self._watch, daemon=True)
        self._thread.start()
        return self

    def __exit__(self, *_: object) -> None:
        self._stop.set()
        self._thread.join()

    @staticmethod
    def _rss(pid: str) -> int:
        try:
            return int(Path(f"/proc/{pid}/statm").read_text().split()[1]) * 4096
        except (OSError, IndexError):
            return 0

    def _own(self) -> int:
        return self._rss("self")

    def _watch(self) -> None:
        while not self._stop.wait(0.01):
            total = 0
            for task in Path("/proc/self/task").iterdir():
                try:
                    pids = (task / "children").read_text().split()
                except OSError:
                    continue
                total += sum(self._rss(p) for p in pids)
            self.tools = max(self.tools, total)
            self.server = max(self.server, self._own() - self._first)


@pytest.fixture(scope="module")
def large(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Path]:
    """4K at about 80 Mbit/s, 12 seconds, in a file of 40 GB: the rest of it is a hole."""
    if sys.platform != "linux":
        pytest.skip("needs sparse files")
    folder = tmp_path_factory.mktemp("large")
    small = vk.make(
        folder, "small.mov", "-f", "lavfi", "-i",
        f"testsrc2=size=3840x2160:rate=30:duration={SECONDS},noise=alls=24:allf=t", *SOUND,
        "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-g", "30",
        "-b:v", "80M", "-maxrate", "100M", "-bufsize", "100M", "-c:a", "pcm_s16le",
    )  # fmt: skip
    yield ck.with_hole(small, folder / "large.mov", 40 * 1024**3)


async def test_a_file_of_40_gb(
    large: Path, settings: Settings, tmp_path: Path, rows: list[np.ndarray],
    capsys: pytest.CaptureFixture[str],
) -> None:  # fmt: skip
    lines = ["\nfile: 43 GB, 4K H.264 of 80 Mbit/s, 12 s, bucket 260 ms away"]

    async def measure(what: str, work: Callable[[VideoCuts, EncryptedStore, Video], Any]) -> Any:
        bucket = ck.LazyBucket(delay=0.26)
        cuts, video = VideoCuts(settings), stored(bucket, large)
        began = time.monotonic()
        with Meter() as meter:
            out = await work(cuts, EncryptedStore(bucket), video)
        lines.append(
            f"{what}: {time.monotonic() - began:.1f} s, {bucket.sent / 1e6:.1f} MB in "
            f"{bucket.requests} requests, tools {meter.tools / 1e6:.0f} MB, "
            f"server +{meter.server / 1e6:.0f} MB"
        )
        assert bucket.sent < 300_000_000 and bucket.requests < 40 and bucket.open == 0
        nothing_left(settings)
        return out

    async def fetch(cuts: VideoCuts, store: EncryptedStore, video: Video) -> tuple[Clip, Path]:
        clip = await cuts.clip(store, video, 3.5, 8.5, quality="original", remove_location=True)
        return clip, await saved(clip, tmp_path)

    sheet = await measure(
        "contact sheet of 12", lambda c, s, v: c.contact_sheet(s, v, max_bytes=100_000, count=12)
    )
    cells = ck.cells(rows[-1], sheet.columns, 12)
    height, width = cells[0].shape[:2]
    compare(sheet, rows[-1], ck.whole(large.with_name("small.mov"), width, height))
    await measure(
        "9 pictures of 2 s", lambda c, s, v: c.frames(s, v, 5, 7, count=9, max_bytes=100_000)
    )
    clip, file = await measure("clip of 5 s", fetch)
    assert clip.start == 3 and file.stat().st_size == clip.size
    assert abs(float(vk.ffprobe(file)["format"]["duration"]) - 5.5) < 0.05

    async def two(cuts: VideoCuts, store: EncryptedStore, video: Video) -> None:
        await asyncio.gather(
            *[cuts.frames(store, video, 5, 7, count=9, max_bytes=100_000) for _ in range(2)]
        )

    await measure("two of those at once", two)
    with capsys.disabled():
        print("\n".join(lines))


async def test_a_long_small_copy(
    settings: Settings, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """What most calls work on: the 720p copy, here of three minutes."""
    path = vk.make(
        tmp_path, "copy.mp4", "-f", "lavfi", "-i", "testsrc2=size=1280x720:rate=30:duration=180",
        "-f", "lavfi", "-i", f"{CHIRP}:d=180", "-c:v", "libx264", "-preset", "ultrafast",
        "-pix_fmt", "yuv420p", "-b:v", "3M", *AAC, "-movflags", "+faststart",
    )  # fmt: skip
    bucket = ck.LazyBucket(delay=0.26)
    video = ck.video(None, bucket.add(path, "video", "video/mp4"))
    cuts, store = VideoCuts(settings), EncryptedStore(bucket)
    lines = [f"\nfile: {path.stat().st_size / 1e6:.0f} MB, 720p, 180 s"]
    for what in ("contact sheet of 16", "16 pictures of 60 s", "clip of 60 s"):
        bucket.sent = bucket.requests = 0
        began = time.monotonic()
        with Meter() as meter:
            if what.startswith("contact"):
                sheet = await cuts.contact_sheet(store, video, max_bytes=100_000)
                assert (len(sheet.times), sheet.quality) == (16, "preview")
            elif what.startswith("16"):
                sheet = await cuts.frames(store, video, 60, 120, count=16, max_bytes=100_000)
                assert len(sheet.times) == 16
            else:
                clip = await cuts.clip(
                    store, video, 60, 120, quality="preview", remove_location=True
                )
                await saved(clip, tmp_path)
                assert clip.quality == "preview"
        lines.append(
            f"{what}: {time.monotonic() - began:.1f} s, {bucket.sent / 1e6:.1f} MB in "
            f"{bucket.requests} requests, tools {meter.tools / 1e6:.0f} MB, "
            f"server +{meter.server / 1e6:.0f} MB"
        )
        assert bucket.requests < 40
    with capsys.disabled():
        print("\n".join(lines))
