"""Text in a picture: where its lines are, and what they say.

Two models of PaddleOCR (PP-OCR, Apache-2.0), used as PaddleOCR uses them. ``find`` gives each pixel
the chance that it belongs to text, and makes a turned rectangle of every patch of such pixels
(``DBPostProcess``). ``read`` cuts out each rectangle, makes it 48 pixels high, and takes the most
likely letter at each step (``CTCLabelDecode``). A page upside down is not read.

A picture is ``uint8``, height x width x 3, RGB, upright, as in ``faces_image``. What was read never
goes into a log or an error, so it is not in a repr.
"""

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, fields
from typing import Any

import numpy as np
from numpy.typing import NDArray

from openphotos.ml.faces_detect import ModelMismatch, Session
from openphotos.ml.faces_image import Floats, Matrix, Pixels, check_picture, warp

STEP = 32  # the sides that the first model takes are multiples of it
HEIGHT = 48  # of a line for the second model
NARROWEST, WIDEST = 320, 3200
PIXELS_AT_ONCE = 2400  # of width, in one run of the second model
_MEAN = np.array([0.485, 0.456, 0.406], np.float32) * 255  # of blue, green, red: as it was trained
_SPREAD = np.array([0.229, 0.224, 0.225], np.float32) * 255


@dataclass(frozen=True)
class Rules:
    """``settings`` of the model in the manifest."""

    pixel: float = 0.2  # from here a pixel is text
    patch: float = 0.45  # and a patch, on average
    grow: float = 1.4  # the patches are thinner than the lines
    thinnest: float = 3.0  # pixels, of a patch
    most: int = 400  # lines of one picture, the largest
    sure: float = 0.5  # a line read with less is dropped

    @classmethod
    def of(cls, settings: Mapping[str, Any]) -> "Rules":
        return cls(**{f.name: settings[f.name] for f in fields(cls) if f.name in settings})


@dataclass(frozen=True)
class Place:
    """A turned rectangle, in pixels: its middle, its length and height, and its turn."""

    x: float
    y: float
    along: float
    across: float
    turn: float  # radians, clockwise on the screen

    def scaled(self, factor: float) -> "Place":
        return Place(
            self.x * factor, self.y * factor, self.along * factor, self.across * factor, self.turn
        )


@dataclass(frozen=True)
class Line:
    place: Place
    sure: float
    text: str = field(repr=False)


# --- Where --------------------------------------------------------------------------------------


def _canvas(picture: Pixels) -> Floats:
    """1 x 3 x height x width, blue first, filled up to whole steps."""
    height, width = picture.shape[:2]
    canvas = np.zeros((1, 3, -(-height // STEP) * STEP, -(-width // STEP) * STEP), np.float32)
    for channel in range(3):
        canvas[0, channel, :height, :width] = (
            picture[:, :, 2 - channel] - _MEAN[channel]
        ) / _SPREAD[channel]
    return canvas


@dataclass(frozen=True)
class _Runs:
    """Pixels side by side in one row, from ``start`` up to before ``end``."""

    row: NDArray[np.intp]
    start: NDArray[np.intp]
    end: NDArray[np.intp]


def _runs(mask: NDArray[np.bool_]) -> _Runs:
    padded = np.zeros((mask.shape[0], mask.shape[1] + 2), np.int8)
    padded[:, 1:-1] = mask
    change = np.diff(padded, axis=1)
    row, start = np.nonzero(change == 1)
    return _Runs(row, start, np.nonzero(change == -1)[1])


def _patches(runs: _Runs, width: int) -> NDArray[np.intp]:
    """For each run the number of its patch: runs that touch, also at a corner, share one."""
    wide = width + 2  # so that nothing reaches into the next row
    starts, ends = runs.row * wide + runs.start, runs.row * wide + runs.end
    low = np.searchsorted(ends, starts + wide, "left")
    high = np.searchsorted(starts, ends + wide, "right")
    parent = list(range(len(starts)))

    def root(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for i, (first, last) in enumerate(zip(low.tolist(), high.tolist(), strict=True)):
        for j in range(first, last):
            a, b = root(i), root(j)
            if a != b:
                parent[max(a, b)] = min(a, b)
    return np.array([root(i) for i in range(len(parent))], np.intp)


def _hull(points: Matrix) -> Matrix:
    """Convex, without the points on its sides. ``points`` are sorted by row, then column."""

    def half(ordered: list[list[float]]) -> list[list[float]]:
        kept: list[list[float]] = []
        for x, y in ordered:
            while len(kept) > 1:
                (ax, ay), (bx, by) = kept[-2], kept[-1]
                if (bx - ax) * (y - ay) - (by - ay) * (x - ax) > 0:
                    break
                kept.pop()
            kept.append([x, y])
        return kept[:-1]

    ordered: list[list[float]] = points.tolist()
    return np.array(half(ordered) + half(ordered[::-1]) or ordered[:1], np.float64)


def _smallest(points: Matrix) -> Place:
    """The smallest rectangle around them; one of its sides lies on a side of the hull."""
    hull = _hull(points)
    sides = np.roll(hull, -1, axis=0) - hull
    turns = np.unique(np.arctan2(sides[:, 1], sides[:, 0]) % (math.pi / 2))
    cos, sin = np.cos(turns), np.sin(turns)
    u = np.outer(cos, hull[:, 0]) + np.outer(sin, hull[:, 1])
    v = -np.outer(sin, hull[:, 0]) + np.outer(cos, hull[:, 1])
    along, across = np.ptp(u, axis=1), np.ptp(v, axis=1)
    best = int(np.argmin(along * across))
    turn, long, tall = float(turns[best]), float(along[best]), float(across[best])
    mu, mv = (u[best].max() + u[best].min()) / 2, (v[best].max() + v[best].min()) / 2
    x = float(mu * cos[best] - mv * sin[best])
    y = float(mu * sin[best] + mv * cos[best])
    if turn > math.pi / 4:  # the other side is nearer to level
        turn, long, tall = turn - math.pi / 2, tall, long
    return Place(x, y, long, tall, turn)


def places(chances: Floats, rules: Rules) -> list[Place]:
    """The lines in the first model's answer (height x width), the largest if there are too many."""
    runs = _runs(chances > rules.pixel)
    if not len(runs.row):
        return []
    patch = _patches(runs, chances.shape[1])
    # Sums along the rows, to have that of each run without a loop.
    summed = np.zeros((chances.shape[0], chances.shape[1] + 1), np.float64)
    np.cumsum(chances, axis=1, out=summed[:, 1:])
    weight = summed[runs.row, runs.end] - summed[runs.row, runs.start]
    order = np.argsort(patch, kind="stable")
    found: list[tuple[int, Place]] = []
    for mine in np.split(order, np.flatnonzero(np.diff(patch[order])) + 1):
        pixels = int((runs.end[mine] - runs.start[mine]).sum())
        if pixels < rules.thinnest**2 or weight[mine].sum() / pixels < rules.patch:
            continue
        across = np.stack([runs.start[mine], runs.end[mine] - 1], 1).reshape(-1)
        down = np.repeat(runs.row[mine], 2)
        place = _smallest(np.stack([across, down], 1).astype(np.float64))
        long, tall = place.along, place.across
        if min(long, tall) < rules.thinnest:
            continue
        more = long * tall * rules.grow / (long + tall)  # both sides together
        found.append((pixels, Place(place.x, place.y, long + more, tall + more, place.turn)))
    if len(found) > rules.most:
        found = sorted(found, key=lambda one: -one[0])[: rules.most]
    return [place for _, place in found]


def find(session: Session, picture: Pixels, rules: Rules) -> list[Place]:
    """The lines of text, from the top."""
    check_picture(picture)
    (answer,) = session.run(None, {session.get_inputs()[0].name: _canvas(picture)})
    height, width = picture.shape[:2]
    if answer.ndim != 4 or answer.shape[0] != 1 or answer.shape[2] < height:
        raise ModelMismatch("the text detector's output")
    return in_order(places(np.asarray(answer[0, 0, :height, :width], np.float32), rules))


def in_order(found: Sequence[Place]) -> list[Place]:
    """From the top, and from the left where they stand side by side."""
    rows: list[list[Place]] = []
    for place in sorted(found, key=lambda p: p.y):
        first = rows[-1][0] if rows else None
        if first and place.y - first.y < min(first.across, place.across) / 2:
            rows[-1].append(place)
        else:
            rows.append([place])
    return [place for row in rows for place in sorted(row, key=lambda p: p.x)]


# --- What ---------------------------------------------------------------------------------------


def letters(settings: bytes) -> list[str]:
    """The letters that the second model knows, from the ``inference.yml`` beside it: the last
    thing in the file, one to a line, some of them quoted."""
    _, found, rest = settings.decode("utf-8").partition("\n  character_dict:\n")
    out: list[str] = []
    for line in rest.split("\n"):
        if not line:
            continue
        letter = line.removeprefix("  - ")
        if letter == line:
            raise ModelMismatch("the list of letters")
        if len(letter) > 2 and letter[0] == letter[-1] and letter[0] in "'\"":
            letter = letter[1:-1].replace("''", "'")
        out.append(letter)
    if not found or not out or not all(out):
        raise ModelMismatch("the list of letters")
    return out


def cut_line(picture: Pixels, place: Place) -> Pixels:
    """The line, level and 48 pixels high. One that runs down the picture is turned."""
    along, across, turn = place.along, place.across, place.turn
    if across >= 1.5 * along:
        along, across, turn = across, along, turn + math.pi / 2
    width = min(WIDEST, max(1, math.ceil(HEIGHT * along / across)))
    a, b = along / width, across / HEIGHT
    cos, sin = math.cos(turn), math.sin(turn)
    matrix = np.array([[a * cos, -b * sin], [a * sin, b * cos]])
    middle = np.array([(width - 1) / 2, (HEIGHT - 1) / 2])
    shift = np.array([place.x, place.y]) - matrix @ middle
    return warp(picture, np.column_stack([matrix, shift]), width, HEIGHT, repeat_edge=True)


def decode(answer: NDArray[Any], known: Sequence[str]) -> list[tuple[str, float]]:
    """The text of each line, and how sure the model is on average. ``answer`` is lines x steps x
    letters: nothing, those that are ``known``, and a space."""
    if answer.ndim != 3 or answer.shape[2] != len(known) + 2:
        raise ModelMismatch("the text recogniser's output")
    out: list[tuple[str, float]] = []
    for line, chosen in zip(answer, answer.argmax(axis=2), strict=True):
        new = chosen != 0
        new[1:] &= chosen[1:] != chosen[:-1]
        at = np.flatnonzero(new)
        said: list[int] = chosen[at].tolist()
        text = "".join(known[i - 1] if i <= len(known) else " " for i in said)
        out.append((text, float(line[at, chosen[at]].mean()) if len(at) else 0.0))
    return out


def _batches(widths: Sequence[int]) -> list[list[int]]:
    """Lines of about the same length together, and not many long ones."""
    batches: list[list[int]] = []
    for i in sorted(range(len(widths)), key=lambda i: widths[i]):
        wide = max(NARROWEST, widths[i])
        if batches and wide * (len(batches[-1]) + 1) <= PIXELS_AT_ONCE:
            batches[-1].append(i)
        else:
            batches.append([i])
    return batches


def read(
    session: Session, picture: Pixels, found: Sequence[Place], known: Sequence[str], rules: Rules
) -> list[Line]:
    """What the lines say, in the same order, without those that are not sure."""
    cuts = [cut_line(picture, place) for place in found]
    said: dict[int, tuple[str, float]] = {}
    for batch in _batches([cut.shape[1] for cut in cuts]):
        widest = max(NARROWEST, *(cuts[i].shape[1] for i in batch))
        given = np.zeros((len(batch), 3, HEIGHT, widest), np.float32)
        for at, i in enumerate(batch):
            blue_first = cuts[i][:, :, ::-1].transpose(2, 0, 1).astype(np.float32)
            given[at, :, :, : cuts[i].shape[1]] = blue_first / 127.5 - 1
        (answer,) = session.run(None, {session.get_inputs()[0].name: given})
        said.update(zip(batch, decode(np.asarray(answer), known), strict=True))
    lines = [Line(place, said[i][1], said[i][0].strip()) for i, place in enumerate(found)]
    return [line for line in lines if line.text and line.sure >= rules.sure]
