"""Finds faces with YuNet (OpenCV Zoo: ``face_detection_yunet_2023mar.onnx``, or ``2026may``, the
same weights with a free input size).

The model, as ``cv::FaceDetectorYN`` uses it (``modules/objdetect/src/face_detect.cpp``):

* Input: 1 x 3 x height x width, float32, **BGR**, 0 to 255 as it is, sides a multiple of 32, the
  rest filled with black at the right and the bottom. The 2023 file only takes 640 x 640.
* Output: for each stride s of 8, 16 and 32, one row per cell (row by row): ``cls_s`` and
  ``obj_s`` (1 value each, already 0 to 1), ``bbox_s`` (4) and ``kps_s`` (10).
* Score: sqrt(cls * obj). Box: centre ((column + b0) * s, (row + b1) * s), size (exp(b2) * s,
  exp(b3) * s). Landmarks: ((column + k0) * s, (row + k1) * s) and so on: the person's right eye,
  left eye, tip of the nose, right and left corner of the mouth.

It was trained on faces of about 10 to 300 pixels. So a picture is looked at twice: at 640 pixels,
and small, for a face that fills it.
"""

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Protocol

import numpy as np
from numpy.typing import NDArray

from openphotos.ml.faces_image import Floats, Matrix, Pixels, check_picture, resize

STRIDES = (8, 16, 32)
LONG_SIDES = (640, 256)  # pixels the long side of the picture has when it is looked at
MAX_BEFORE_NMS = 5000


class Session(Protocol):
    """What is used of ``onnxruntime.InferenceSession``."""

    def get_inputs(self) -> Sequence[Any]: ...
    def get_outputs(self) -> Sequence[Any]: ...
    def run(self, output_names: Any, input_feed: Any, /) -> Sequence[Any]: ...


class ModelMismatch(Exception):
    """The model does not have the inputs or outputs this code was written for."""


@dataclass(frozen=True)
class DetectRules:
    min_score: float = 0.80
    # Shorter side of the box, in pixels of the picture at 1024 pixels (or less, if it is less).
    min_side: float = 40.0
    max_overlap: float = 0.3  # intersection over union above which two boxes are one face
    max_faces: int = 100  # of one picture; the largest are kept


@dataclass(frozen=True)
class Found:
    """Everything as a part of the upright picture: (0, 0) is its corner, (1, 1) the other one."""

    box: tuple[float, float, float, float]  # x, y, width, height; inside the picture
    landmarks: Matrix  # 5 x 2; may lie outside
    score: float


@dataclass(frozen=True)
class Candidates:
    boxes: Matrix  # n x 4: x, y, width, height
    landmarks: Matrix  # n x 5 x 2
    scores: NDArray[np.float64]


def decode(
    outputs: Mapping[str, NDArray[Any]], width: int, height: int, min_score: float
) -> Candidates:
    """The candidates over ``min_score``, in pixels of the model's input."""
    boxes, landmarks, scores = [], [], []
    for stride in STRIDES:
        columns, rows = width // stride, height // stride
        try:
            cls, obj, box, kps = (
                np.asarray(outputs[f"{name}_{stride}"], dtype=np.float64).reshape(
                    rows * columns, size
                )
                for name, size in (("cls", 1), ("obj", 1), ("bbox", 4), ("kps", 10))
            )
        except (KeyError, ValueError) as exc:
            raise ModelMismatch(f"the face detector's outputs for stride {stride}") from exc
        score = np.sqrt(np.clip(cls[:, 0], 0, 1) * np.clip(obj[:, 0], 0, 1))
        usable = np.isfinite(box).all(axis=1) & np.isfinite(kps).all(axis=1)
        keep = np.flatnonzero((score >= min_score) & usable)  # "not a number" is not >=
        cell = np.column_stack([keep % columns, keep // columns]).astype(np.float64)
        size = np.exp(np.minimum(box[keep, 2:], 20.0)) * stride
        centre = (cell + box[keep, :2]) * stride
        boxes.append(np.hstack([centre - size / 2, size]))
        landmarks.append((kps[keep].reshape(-1, 5, 2) + cell[:, None, :]) * stride)
        scores.append(score[keep])
    return Candidates(np.concatenate(boxes), np.concatenate(landmarks), np.concatenate(scores))


def suppress(candidates: Candidates, max_overlap: float) -> list[int]:
    """Non-maximum suppression: the rows to keep, best score first."""
    order = np.argsort(-candidates.scores, kind="stable")[:MAX_BEFORE_NMS]
    x, y, w, h = candidates.boxes.T
    area = w * h
    kept: list[int] = []
    while order.size:
        best, rest = int(order[0]), order[1:]
        kept.append(best)
        across = np.minimum(x[best] + w[best], x[rest] + w[rest]) - np.maximum(x[best], x[rest])
        down = np.minimum(y[best] + h[best], y[rest] + h[rest]) - np.maximum(y[best], y[rest])
        shared = np.maximum(across, 0) * np.maximum(down, 0)
        order = rest[shared <= max_overlap * (area[best] + area[rest] - shared)]
    return kept


def letterbox(
    picture: Pixels, long_side: int, fixed: tuple[int, int] | None = None
) -> tuple[Floats, tuple[int, int]]:
    """The model's input with the picture in its top left corner, never enlarged, and the width
    and height the picture has there. ``fixed`` is the (width, height) the model insists on."""
    height, width = picture.shape[:2]
    scale = min(1.0, long_side / max(width, height))
    if fixed is not None:
        scale = min(scale, fixed[0] / width, fixed[1] / height)
    w, h = max(1, round(width * scale)), max(1, round(height * scale))
    across, down = fixed or (math.ceil(w / 32) * 32, math.ceil(h / 32) * 32)
    canvas = np.zeros((1, 3, down, across), dtype=np.float32)
    small = picture if (w, h) == (width, height) else resize(picture, w, h)
    canvas[0, :, :h, :w] = small[:, :, ::-1].transpose(2, 0, 1)
    return canvas, (w, h)


def _fixed_size(shape: Sequence[Any]) -> tuple[int, int] | None:
    if len(shape) != 4:
        raise ModelMismatch("the face detector's input")
    height, width = shape[2], shape[3]
    if not isinstance(height, int) or not isinstance(width, int):  # a name, or None: free
        return None
    if height < 32 or width < 32 or height % 32 or width % 32:
        raise ModelMismatch("the face detector's input size")
    return width, height


def detect(session: Session, picture: Pixels, rules: DetectRules | None = None) -> list[Found]:
    """The faces that are clear and large enough, the largest first."""
    rules = rules or DetectRules()
    check_picture(picture)
    height, width = picture.shape[:2]
    model_input = session.get_inputs()[0]
    fixed = _fixed_size(model_input.shape)
    names = [output.name for output in session.get_outputs()]
    passes: list[Candidates] = []
    for long_side in sorted({min(side, max(width, height)) for side in LONG_SIDES}, reverse=True):
        canvas, (w, h) = letterbox(picture, long_side, fixed)
        outputs = dict(zip(names, session.run(None, {model_input.name: canvas}), strict=True))
        found = decode(outputs, canvas.shape[3], canvas.shape[2], rules.min_score)
        back = np.array([width / w, height / h])
        passes.append(
            Candidates(found.boxes * np.tile(back, 2), found.landmarks * back, found.scores)
        )
    every = Candidates(
        np.concatenate([each.boxes for each in passes]),
        np.concatenate([each.landmarks for each in passes]),
        np.concatenate([each.scores for each in passes]),
    )
    faces: list[Found] = []
    for row in suppress(every, rules.max_overlap):
        x, y, w, h = every.boxes[row]
        left, top = max(x, 0.0), max(y, 0.0)
        right, bottom = min(x + w, width), min(y + h, height)
        if side_at_1024(right - left, bottom - top, picture) < rules.min_side:
            continue
        box = (
            float(left / width),
            float(top / height),
            float((right - left) / width),
            float((bottom - top) / height),
        )
        points = every.landmarks[row] / np.array([width, height], dtype=np.float64)
        faces.append(Found(box, points, float(every.scores[row])))
    faces.sort(key=lambda face: (-face.box[2] * face.box[3], -face.score, face.box))
    return faces[: rules.max_faces]


def side_at_1024(width: float, height: float, picture: Pixels) -> float:
    """The shorter side of a box in ``picture``, had that been made 1024 pixels long at most."""
    return min(width, height) * min(1.0, 1024 / max(picture.shape[:2]))
