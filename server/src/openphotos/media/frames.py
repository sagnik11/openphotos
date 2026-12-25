"""Which pictures of a video to decode for a set of moments, and how they are laid out on one sheet.

Pure functions: no reading, no processes. ``openphotos.media.clips`` does the work.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from fractions import Fraction
from math import ceil

import numpy as np

from openphotos.media.ffmpeg import PROTOCOLS, TONEMAP
from openphotos.media.mp4cut import Stretch
from openphotos.media.mp4index import Movie, Track, ints

# 720 pictures of 4K: about half a minute on one core.
MAX_DECODED_PIXELS = 6_000_000_000
MAX_DECODED = 20_000  # pictures, whatever their size
ROUNDING = Fraction(1, 2000)  # times go out in milliseconds and come back that way
GAP = 4  # pixels between the pictures of a sheet


@dataclass(frozen=True, slots=True)
class Shot:
    sample: int
    time: Fraction  # when it is really shown


def spread(start: Fraction, end: Fraction, count: int) -> list[Fraction]:
    """``count`` times from ``start`` to ``end``, both included."""
    if count == 1 or end <= start:
        return [start]
    return [start + (end - start) * i / (count - 1) for i in range(count)]


def middles(length: Fraction, count: int) -> list[Fraction]:
    """The middles of ``count`` equal parts of the whole video."""
    return [length * (2 * i + 1) / (2 * count) for i in range(count)]


def pick(movie: Movie, times: Sequence[Fraction], slack: Fraction | None) -> list[Shot]:
    """The pictures on the screen at ``times``, each once, in the order of the film. A key picture
    less than ``slack`` seconds away will do instead (``None``: however far), because it can be
    decoded on its own."""
    track, samples = movie.video, movie.video.samples
    shots: dict[int, Shot] = {}
    for time in times:
        edit = track.edit_at(time)
        sample = samples.shown_at(track.media_time(edit, time + ROUNDING))
        key = samples.nearest_key(sample)
        shown = samples.shown(ints([sample, key]))
        stop = edit.media + edit.length * track.timescale
        inside = edit.media <= shown[1] < stop
        away = Fraction(abs(int(shown[1] - shown[0])), track.timescale)
        if key != sample and inside and (slack is None or away <= slack):
            sample = key
        when = track.film_time(edit, int(samples.shown(ints([sample]))[0]))
        shots.setdefault(sample, Shot(sample, max(when, edit.start)))
    return sorted(shots.values(), key=lambda s: s.time)


def stretches(track: Track, shots: Sequence[Shot]) -> list[Stretch]:
    """What has to be decoded for ``shots``: from a key picture to the last one that follows it."""
    out: list[Stretch] = []
    for first, sample in sorted((track.samples.key_for(s.sample), s.sample) for s in shots):
        if out and first < out[-1].stop:
            out[-1] = Stretch(out[-1].first, max(out[-1].stop, sample + 1))
        else:
            out.append(Stretch(first, sample + 1))
    return out


def affordable(track: Track, wanted: Sequence[Stretch]) -> bool:
    """Can this be decoded in reasonable time?"""
    count = sum(s.stop - s.first for s in wanted)
    return count <= MAX_DECODED and count * track.width * track.height <= MAX_DECODED_PIXELS


# --- The sheet ------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Layout:
    columns: int
    rows: int
    width: int  # of one picture
    height: int

    @property
    def sheet(self) -> tuple[int, int]:
        return (
            self.columns * (self.width + GAP) - GAP,
            self.rows * (self.height + GAP) - GAP,
        )


def layout(count: int, width: int, height: int, max_edge: int) -> Layout:
    """The grid in which ``count`` pictures of this shape come out largest inside a square of
    ``max_edge``. Never larger than they are."""
    best: Layout | None = None
    for columns in range(1, count + 1):
        rows = -(-count // columns)
        room_w = (max_edge + GAP) // columns - GAP
        room_h = (max_edge + GAP) // rows - GAP
        if room_w < 2 or room_h < 2:
            continue
        scale = min(room_w / width, room_h / height, 1.0)
        cell = Layout(columns, rows, max(2, int(width * scale)), max(2, int(height * scale)))
        if best is None or cell.width * cell.height > best.width * best.height:
            best = cell
    if best is None:
        raise ValueError("too many pictures for a sheet of this size")
    return best


# 5 x 7 dots for each sign. Drawn here because neither ffmpeg nor libvips can be relied on to find
# a font in the image.
_DOTS = {
    "0": "01110 10001 10011 10101 11001 10001 01110",
    "1": "00100 01100 00100 00100 00100 00100 01110",
    "2": "01110 10001 00001 00010 00100 01000 11111",
    "3": "11111 00010 00100 00010 00001 10001 01110",
    "4": "00010 00110 01010 10010 11111 00010 00010",
    "5": "11111 10000 11110 00001 00001 10001 01110",
    "6": "00110 01000 10000 11110 10001 10001 01110",
    "7": "11111 00001 00010 00100 01000 01000 01000",
    "8": "01110 10001 10001 01110 10001 10001 01110",
    "9": "01110 10001 10001 01111 00001 00010 01100",
    ":": "0 1 1 0 1 1 0",
    ".": "0 0 0 0 0 1 1",
}


def clock(time: Fraction, decimals: int) -> str:
    """``1:02:03.45``: rounded up, so that the picture is on at the time that is printed."""
    unit = 10**decimals
    ticks = ceil(time * unit)
    seconds, part = divmod(ticks, unit)
    minutes, seconds = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    text = f"{hours}:{minutes:02}:{seconds:02}" if hours else f"{minutes}:{seconds:02}"
    return f"{text}.{part:0{decimals}}"


def _label(text: str, scale: int) -> np.ndarray:
    """White signs on black, one byte a dot."""
    signs = [
        np.array([[int(c) for c in row] for row in _DOTS[sign].split()], dtype=np.uint8)
        for sign in text
    ]
    space = np.zeros((7, 1), dtype=np.uint8)
    line = np.concatenate([part for sign in signs for part in (space, sign)] + [space], axis=1)
    line = np.pad(line, 1)
    return np.repeat(np.repeat(line, scale, axis=0), scale, axis=1) * 255


def draw(pictures: Sequence[bytes], times: Sequence[Fraction], grid: Layout) -> bytes:
    """RGB rows of a sheet with the pictures in reading order, each with its time in the corner."""
    width, height = grid.sheet
    canvas = np.zeros((height, width, 3), dtype=np.uint8)
    steps = [b - a for a, b in zip(times, times[1:], strict=False)]
    decimals = 3 if steps and min(steps) < Fraction(1, 50) else 2
    scale = max(1, min(grid.height // 100 + 1, 5))
    for i, (picture, time) in enumerate(zip(pictures, times, strict=True)):
        cell = np.frombuffer(picture, dtype=np.uint8).reshape(grid.height, grid.width, 3)
        y = i // grid.columns * (grid.height + GAP)
        x = i % grid.columns * (grid.width + GAP)
        canvas[y : y + grid.height, x : x + grid.width] = cell
        label = _label(clock(time, decimals), scale)[: grid.height, : grid.width]
        bottom = y + grid.height
        canvas[bottom - label.shape[0] : bottom, x : x + label.shape[1]] = label[:, :, None]
    return canvas.tobytes()


def decode_command(
    ffmpeg: str, shown: Sequence[int], grid: Layout, *, threads: int, tonemap: bool
) -> list[str]:
    """The pictures shown at ``shown`` (in the clock of the file that comes in through the pipe),
    upright, in the size of a cell, as bare RGB rows one after the other."""
    wanted = "+".join(f"eq(pts,{time})" for time in shown)
    chain = [f"select='{wanted}'", f"scale={grid.width}:{grid.height}"]
    if tonemap:
        chain.append(TONEMAP)
    return [
        ffmpeg,
        "-nostdin",
        "-hide_banner",
        "-nostats",
        "-v",
        "error",
        "-protocol_whitelist",
        PROTOCOLS,
        "-threads",
        str(threads),
        "-copyts",
        "-f",
        "mov",
        "-i",
        "pipe:0",
        "-map",
        "0:v:0",
        "-an",
        "-sn",
        "-dn",
        "-vf",
        ",".join(chain),
        "-fps_mode",
        "passthrough",
        "-frames:v",
        str(len(shown)),
        "-pix_fmt",
        "rgb24",
        "-f",
        "rawvideo",
        "pipe:1",
    ]
