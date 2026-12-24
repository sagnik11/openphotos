"""Pixels and geometry for faces: crop, shrink and turn a picture that is an RGB array.

A picture is ``uint8``, height x width x 3, RGB, upright. A point is (x, y) in pixels, where the
centre of the first pixel is (0, 0), as in OpenCV: the models are used with its warps.

Decoding and encoding are not here. Image files are only opened in the sandboxed decoder
(``openphotos.media.sandbox``), which can hand over the pixels.
"""

import math
from typing import Any

import numpy as np
from numpy.typing import NDArray

Pixels = NDArray[np.uint8]
Floats = NDArray[np.float32]
Matrix = NDArray[np.float64]

# Far more than a real face needs. Landmarks that make no sense must not cost memory.
MAX_SHRINK = 64


def check_picture(picture: Pixels) -> None:
    if picture.dtype != np.uint8 or picture.ndim != 3 or picture.shape[2] != 3:
        raise ValueError("a picture is a uint8 array of height x width x 3")
    if picture.shape[0] == 0 or picture.shape[1] == 0:
        raise ValueError("the picture is empty")


def shrink(picture: Pixels, factor: int) -> Floats:
    """Averages squares of ``factor`` pixels; the last row and column are repeated to fill one.
    ``factor`` is at most ``MAX_SHRINK``."""
    height, width = picture.shape[:2]
    below, beside = -height % factor, -width % factor
    if below or beside:
        picture = np.pad(picture, ((0, below), (0, beside), (0, 0)), mode="edge")
    rows, columns = picture.shape[0] // factor, picture.shape[1] // factor
    squares = picture.reshape(rows, factor, columns, factor, 3)
    # Summed as whole numbers: no large array of floats.
    total = squares.sum(axis=(1, 3), dtype=np.uint32)
    return np.asarray(total.astype(np.float32) / (factor * factor), dtype=np.float32)


def _sample(source: NDArray[Any], x: Matrix, y: Matrix, *, repeat_edge: bool) -> Floats:
    """Bilinear. Outside the picture is black, or its nearest edge."""
    height, width = source.shape[:2]
    left, top = np.floor(x), np.floor(y)
    fx, fy = (x - left).astype(np.float32), (y - top).astype(np.float32)
    # Far outside is as good as just outside, and fits an index.
    x0 = np.clip(left, -2, width).astype(np.intp)
    y0 = np.clip(top, -2, height).astype(np.intp)
    out = np.zeros((*x.shape, source.shape[2]), dtype=np.float32)
    for column, wx in ((x0, 1 - fx), (x0 + 1, fx)):
        for row, wy in ((y0, 1 - fy), (y0 + 1, fy)):
            weight = wx * wy
            if not repeat_edge:
                inside = (column >= 0) & (column < width) & (row >= 0) & (row < height)
                weight = weight * inside
            values = source[np.clip(row, 0, height - 1), np.clip(column, 0, width - 1)]
            out += values * weight[..., None]
    return out


def warp(
    picture: Pixels, to_source: Matrix, width: int, height: int, *, repeat_edge: bool = False
) -> Pixels:
    """A ``width`` x ``height`` picture whose point p shows the source at ``to_source`` (2 x 3)
    times (p, 1).

    Like ``cv::warpAffine`` with ``INTER_LINEAR``, except that a source at least twice as large is
    averaged down first, so a large face does not come out grainy."""
    across, down = np.meshgrid(
        np.arange(width, dtype=np.float64), np.arange(height, dtype=np.float64)
    )
    x = to_source[0, 0] * across + to_source[0, 1] * down + to_source[0, 2]
    y = to_source[1, 0] * across + to_source[1, 1] * down + to_source[1, 2]
    source: NDArray[Any] = picture
    determinant = to_source[0, 0] * to_source[1, 1] - to_source[0, 1] * to_source[1, 0]
    factor = min(int(math.sqrt(abs(determinant))), MAX_SHRINK)
    if factor >= 2:
        # Only the part that is needed.
        margin = 2 * factor
        x_from = int(np.clip(x.min() - margin, 0, picture.shape[1] - 1))
        y_from = int(np.clip(y.min() - margin, 0, picture.shape[0] - 1))
        x_to = int(np.clip(x.max() + margin, x_from + 1, picture.shape[1]))
        y_to = int(np.clip(y.max() + margin, y_from + 1, picture.shape[0]))
        source = shrink(picture[y_from:y_to, x_from:x_to], factor)
        middle = (factor - 1) / 2
        x, y = (x - x_from - middle) / factor, (y - y_from - middle) / factor
    out = _sample(source, x, y, repeat_edge=repeat_edge)
    return np.clip(np.rint(out), 0, 255).astype(np.uint8)


def cut(picture: Pixels, box: tuple[float, float, float, float], width: int, height: int) -> Pixels:
    """The part ``box`` (left, top, width, height, in pixels from the corner) at a new size."""
    left, top, across, down = box
    sx, sy = across / width, down / height
    to_source = np.array([[sx, 0, left + sx / 2 - 0.5], [0, sy, top + sy / 2 - 0.5]])
    return warp(picture, to_source, width, height, repeat_edge=True)


def resize(picture: Pixels, width: int, height: int) -> Pixels:
    return cut(picture, (0.0, 0.0, picture.shape[1], picture.shape[0]), width, height)


def similarity(points: Matrix, targets: Matrix) -> Matrix | None:
    """The turn, scale and shift (2 x 3) that best takes ``points`` to ``targets``, without
    mirroring; None when the points say nothing (all in one place, not a number).

    The least-squares answer that OpenCV finds with an SVD (``face_recognize.cpp``); in two
    dimensions it has a closed form."""
    middle, target_middle = points.mean(axis=0), targets.mean(axis=0)
    p, t = points - middle, targets - target_middle
    spread = float((p * p).sum())
    if not math.isfinite(spread) or spread < 1e-6:
        return None
    a = float((p * t).sum()) / spread
    b = float((p[:, 0] * t[:, 1] - p[:, 1] * t[:, 0]).sum()) / spread
    if math.hypot(a, b) < 1e-6:
        return None
    turn = np.array([[a, -b], [b, a]])
    return np.column_stack([turn, target_middle - turn @ middle])


def inverse(matrix: Matrix) -> Matrix:
    turn = np.asarray(np.linalg.inv(matrix[:, :2]), dtype=np.float64)
    return np.column_stack([turn, -turn @ matrix[:, 2]])
