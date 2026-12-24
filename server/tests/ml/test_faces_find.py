"""Finding, aligning and describing faces, with made-up models: a session here is a function from
the model's input to its outputs, in the layout of the real files."""

import math
from collections.abc import Callable, Sequence
from types import SimpleNamespace
from typing import Any

import numpy as np
import pytest
from tinyonnx import model, node

from openphotos.ml.faces_detect import (
    STRIDES,
    Candidates,
    DetectRules,
    ModelMismatch,
    decode,
    detect,
    letterbox,
    suppress,
)
from openphotos.ml.faces_embed import (
    TEMPLATE,
    align,
    embed,
    face_picture,
    look_at,
    measure_quality,
)
from openphotos.ml.faces_image import cut, inverse, resize, shrink, similarity, warp
from openphotos.ml.sessions import _open_onnx

# The landmarks of a face in a box of 1 x 1.
IN_BOX = np.array([[0.3, 0.4], [0.7, 0.4], [0.5, 0.6], [0.35, 0.8], [0.65, 0.8]])
RED, BLUE = (200, 10, 20), (10, 20, 200)


class FakeSession:
    def __init__(self, shape: list[Any], outputs: list[str], answer: Callable[..., Any]) -> None:
        self.inputs = [SimpleNamespace(name="data", shape=shape)]
        self.outputs = [SimpleNamespace(name=name) for name in outputs]
        self.answer = answer
        self.seen: list[np.ndarray] = []

    def get_inputs(self) -> Any:
        return self.inputs

    def get_outputs(self) -> Any:
        return self.outputs

    def run(self, output_names: Any, input_feed: Any, /) -> Any:
        assert output_names is None
        (batch,) = input_feed.values()
        assert batch.dtype == np.float32
        self.seen.append(batch)
        return self.answer(batch)


HEADS = [f"{name}_{stride}" for name in ("cls", "obj", "bbox", "kps") for stride in STRIDES]


def heads(width: int, height: int, faces: Sequence[tuple[float, ...]]) -> dict[str, Any]:
    """The outputs that mean ``faces`` (x, y, width, height, score), written by the formulas of
    OpenCV's ``face_detect.cpp`` turned around."""
    out = {}
    for stride in STRIDES:
        cells = (width // stride) * (height // stride)
        for name, size in (("cls", 1), ("obj", 1), ("bbox", 4), ("kps", 10)):
            out[f"{name}_{stride}"] = np.zeros((1, cells, size), dtype=np.float32)
    for x, y, w, h, score in faces:
        stride = 8 if w < 32 else 16 if w < 96 else 32
        cx, cy = (x + w / 2) / stride, (y + h / 2) / stride
        column, row = int(cx), int(cy)
        i = row * (width // stride) + column
        out[f"cls_{stride}"][0, i] = score
        out[f"obj_{stride}"][0, i] = score
        out[f"bbox_{stride}"][0, i] = (
            cx - column,
            cy - row,
            math.log(w / stride),
            math.log(h / stride),
        )
        points = (IN_BOX * (w, h) + (x, y)) / stride - (column, row)
        out[f"kps_{stride}"][0, i] = points.reshape(-1)
    return out


def red_box_detector(shape: list[Any]) -> FakeSession:
    """Finds the red rectangle, if it reads the picture as BGR."""

    def answer(batch: np.ndarray) -> list[np.ndarray]:
        blue, _, red = batch[0]
        height, width = red.shape
        ys, xs = np.nonzero((red > 150) & (blue < 100))
        faces = []
        if len(xs):
            box = (xs.min(), ys.min(), xs.max() + 1 - xs.min(), ys.max() + 1 - ys.min())
            faces = [(*(float(v) for v in box), 0.9)]
        out = heads(width, height, faces)
        return [out[name] for name in HEADS]

    return FakeSession(shape, HEADS, answer)


def scene(width: int, height: int, box: tuple[int, int, int, int]) -> np.ndarray:
    picture = np.full((height, width, 3), BLUE, dtype=np.uint8)
    x, y, w, h = box
    picture[y : y + h, x : x + w] = RED
    return picture


# --- pixels -----------------------------------------------------------------------------------


def test_shrink_averages_squares_and_repeats_the_edge():
    picture = np.arange(5 * 3 * 3, dtype=np.uint8).reshape(3, 5, 3)
    small = shrink(picture, 2)
    assert small.shape == (2, 3, 3)
    assert small[0, 0] == pytest.approx(picture[:2, :2].mean(axis=(0, 1)))
    assert small[1, 2] == pytest.approx(picture[2, 4])


def test_warp_by_whole_pixels_and_by_half_a_pixel():
    rng = np.random.default_rng(1)
    picture = rng.integers(0, 256, (20, 30, 3), dtype=np.uint8)
    moved = warp(picture, np.array([[1.0, 0, 4], [0, 1, 2]]), 30, 20)
    assert (moved[:18, :26] == picture[2:, 4:]).all()
    assert (moved[18:] == 0).all() and (moved[:, 26:] == 0).all()  # black outside
    half = warp(picture, np.array([[1.0, 0, 0.5], [0, 1, 0]]), 29, 20)
    expected = (picture[:, :-1].astype(float) + picture[:, 1:]) / 2
    assert np.abs(half - expected).max() <= 0.5


@pytest.mark.parametrize("size", [(300, 200), (640, 427), (97, 64), (2100, 1400)])
def test_resize_keeps_a_gradient_in_its_place(size: tuple[int, int]):
    x, y = np.meshgrid(np.arange(1024), np.arange(683))
    picture = np.stack([x / 1023 * 255, y / 682 * 255, 0 * x], axis=2).astype(np.uint8)
    out = resize(picture, *size)
    assert out.shape == (size[1], size[0], 3)
    x, y = np.meshgrid((np.arange(size[0]) + 0.5) / size[0], (np.arange(size[1]) + 0.5) / size[1])
    assert np.abs(out[..., 0] - x * 255).max() < 3
    assert np.abs(out[..., 1] - y * 255).max() < 3


def test_a_large_part_is_averaged_not_sampled():
    # A fine check pattern is grey from far away, not black or white.
    picture = np.zeros((800, 800, 3), dtype=np.uint8)
    picture[::2, ::2] = picture[1::2, 1::2] = 255
    out = cut(picture, (100, 100, 640, 640), 100, 100)
    assert out.min() > 100 and out.max() < 155


@pytest.mark.parametrize("degrees", [0, 30, -75, 180])
def test_similarity_finds_turn_scale_and_shift(degrees: float):
    c, s = math.cos(math.radians(degrees)) * 2.5, math.sin(math.radians(degrees)) * 2.5
    matrix = np.array([[c, -s, 12], [s, c, -7]])
    points = TEMPLATE @ matrix[:, :2].T + matrix[:, 2]
    assert similarity(TEMPLATE, points) == pytest.approx(matrix)
    back = similarity(points, TEMPLATE)
    assert back is not None and inverse(back) == pytest.approx(matrix)


def umeyama(points: np.ndarray, targets: np.ndarray) -> np.ndarray:
    """``getSimilarityTransformMatrix`` of OpenCV's ``face_recognize.cpp``, step by step."""
    p, t = points - points.mean(0), targets - targets.mean(0)
    a = t.T @ p / 5
    d = np.array([1.0, -1.0 if np.linalg.det(a) < 0 else 1.0])
    u, s, vt = np.linalg.svd(a)
    turn = u @ np.diag(d) @ vt * (s @ d) / p.var(axis=0).sum()
    return np.column_stack([turn, targets.mean(0) - turn @ points.mean(0)])


def test_similarity_is_opencvs_answer_for_landmarks_that_do_not_fit():
    rng = np.random.default_rng(2)
    for _ in range(50):
        points = TEMPLATE * rng.uniform(0.5, 8) + rng.normal(0, 25, (5, 2))
        assert similarity(points, TEMPLATE) == pytest.approx(umeyama(points, TEMPLATE), abs=1e-9)


def test_landmarks_in_one_place_or_not_numbers_are_refused():
    picture = np.zeros((50, 50, 3), dtype=np.uint8)
    assert align(picture, np.full((5, 2), 7.0)) is None
    assert align(picture, np.full((5, 2), np.nan)) is None


def test_landmarks_far_apart_cost_no_memory():
    aligned = align(np.full((100, 100, 3), 255, dtype=np.uint8), TEMPLATE * 100_000)
    assert aligned is not None and aligned.shape == (112, 112, 3)
    white = np.full((3000, 3000, 3), 255, dtype=np.uint8)
    assert resize(white, 1, 1).tolist() == [[[255, 255, 255]]]


# --- the detector -----------------------------------------------------------------------------


def test_decode_reads_every_stride():
    faces = [(10, 20, 20, 24, 0.9), (200, 100, 60, 70, 0.85), (300, 200, 180, 220, 0.95)]
    found = decode(heads(640, 480, faces), 640, 480, 0.8)
    assert found.boxes == pytest.approx(np.array([face[:4] for face in faces]), abs=1e-3)
    assert found.scores == pytest.approx([0.9, 0.85, 0.95])
    for (x, y, w, h, _), points in zip(faces, found.landmarks, strict=True):
        assert points == pytest.approx(IN_BOX * (w, h) + (x, y), abs=1e-3)


def test_the_score_is_the_root_of_both_parts():
    out = heads(64, 64, [(10, 10, 20, 20, 1.0)])
    out["obj_8"] *= 0.64
    assert decode(out, 64, 64, 0.79).scores == pytest.approx([0.8])
    assert len(decode(out, 64, 64, 0.81).scores) == 0
    out["cls_8"] *= 3  # clamped
    assert decode(out, 64, 64, 0.79).scores == pytest.approx([0.8])


def test_numbers_that_are_none_are_no_face():
    for name in ("cls_8", "bbox_8", "kps_8"):
        out = heads(64, 64, [(10, 10, 20, 20, 1.0)])
        out[name][out[name] != 0] = np.nan
        assert len(decode(out, 64, 64, 0.5).scores) == 0


def test_another_layout_is_refused():
    out = heads(64, 64, [])
    with pytest.raises(ModelMismatch):
        decode(out, 96, 64, 0.5)
    del out["kps_32"]
    with pytest.raises(ModelMismatch):
        decode(out, 64, 64, 0.5)


def test_suppression_keeps_the_best_of_those_that_overlap():
    boxes = np.array([[0, 0, 10, 10], [1, 1, 10, 10], [50, 50, 10, 10], [5, 0, 10, 10]], float)
    scores = np.array([0.85, 0.95, 0.9, 0.8])
    kept = suppress(Candidates(boxes, np.zeros((4, 5, 2)), scores), 0.3)
    assert kept == [1, 2]
    # 50 of 150 shared: a third.
    kept = suppress(Candidates(boxes[[0, 3]], np.zeros((2, 5, 2)), scores[[0, 3]]), 0.34)
    assert kept == [0, 1]


def test_letterbox_puts_the_picture_in_the_corner_as_bgr():
    picture = scene(300, 200, (0, 0, 300, 200))
    canvas, size = letterbox(picture, 640)
    assert canvas.shape == (1, 3, 224, 320) and size == (300, 200)  # not enlarged
    assert canvas[0, :, 199, 299].tolist() == [RED[2], RED[1], RED[0]]
    assert (canvas[0, :, 200:] == 0).all() and (canvas[0, :, :, 300:] == 0).all()
    canvas, size = letterbox(picture, 640, (128, 640))
    assert canvas.shape == (1, 3, 640, 128) and size == (128, 85)


@pytest.mark.parametrize("shape", [[1, 3, 640, 640], [1, 3, "height", "width"], [1, 3, None, None]])
@pytest.mark.parametrize(
    ("size", "box"),
    [
        ((2048, 1365), (900, 300, 160, 200)),
        ((1365, 2048), (100, 1500, 400, 500)),
        ((400, 300), (20, 30, 90, 110)),
        ((2048, 1536), (300, 100, 1200, 1400)),  # fills the picture
    ],
)
def test_a_face_is_found_in_its_place(
    shape: list[Any], size: tuple[int, int], box: tuple[int, int, int, int]
):
    faces = detect(red_box_detector(shape), scene(*size, box))
    assert len(faces) == 1  # seen twice, given once
    tolerance = 4 / 640
    expected = (box[0] / size[0], box[1] / size[1], box[2] / size[0], box[3] / size[1])
    assert faces[0].box == pytest.approx(expected, abs=tolerance)
    x, y, w, h = expected
    assert faces[0].landmarks == pytest.approx(IN_BOX * (w, h) + (x, y), abs=tolerance)
    assert faces[0].score == pytest.approx(0.9)


def fixed_faces(faces: list) -> FakeSession:
    def answer(batch: np.ndarray) -> list[np.ndarray]:
        out = heads(batch.shape[3], batch.shape[2], faces)
        return [out[name] for name in HEADS]

    return FakeSession([1, 3, 640, 640], HEADS, answer)


def test_small_and_doubtful_faces_are_dropped_and_boxes_end_at_the_picture():
    picture = np.zeros((2048, 2048, 3), dtype=np.uint8)
    # 640 pixels of the model are 2048 of the picture, and 1024 in the rule: 25 pixels are 40.
    faces = [(100, 100, 26, 30, 0.9), (200, 100, 24, 30, 0.9), (300, 100, 60, 60, 0.79)]
    faces += [(-20, 300, 80, 80, 0.9)]
    found = detect(fixed_faces(faces), picture, DetectRules())
    boxes = {tuple(round(v * 640) for v in face.box) for face in found}
    # Both passes answer the same numbers here, so the second gives them again 2.5 times larger.
    assert (100, 100, 26, 30) in boxes and (200, 100, 24, 30) not in boxes
    assert (0, 300, 60, 80) in boxes
    assert all(0 <= v <= 1 for face in found for v in face.box)
    areas = [face.box[2] * face.box[3] for face in found]
    assert areas == sorted(areas, reverse=True)
    assert len(detect(fixed_faces(faces), picture, DetectRules(max_faces=1))) == 1


def test_a_picture_must_be_one():
    session = fixed_faces([])
    wrongs: list[Any] = [np.zeros((9, 9), np.uint8), np.zeros((9, 9, 3))]
    for wrong in [*wrongs, np.zeros((0, 9, 3), np.uint8)]:
        with pytest.raises(ValueError):
            detect(session, wrong)
    assert detect(session, np.zeros((1, 9, 3), np.uint8)) == []


# --- what is kept of a face -------------------------------------------------------------------


def test_align_brings_the_landmarks_to_the_template():
    # A dot on each landmark of a turned face ends on the template.
    c, s = math.cos(0.4) * 1.5, math.sin(0.4) * 1.5
    points = np.rint(TEMPLATE @ np.array([[c, s], [-s, c]]) + (90, 60))
    picture = np.zeros((400, 400, 3), dtype=np.uint8)
    for x, y in points.astype(int):
        picture[y - 2 : y + 3, x - 2 : x + 3] = 255
    aligned = align(picture, points)
    assert aligned is not None and aligned.shape == (112, 112, 3)
    for x, y in TEMPLATE:
        assert aligned[round(y), round(x)].min() > 200


def test_embed_gives_rgb_as_it_is_and_normalises():
    session = FakeSession([1, 3, 112, 112], ["fc1"], lambda batch: [np.full((1, 128), 3.0)])
    aligned = np.full((112, 112, 3), RED, dtype=np.uint8)
    vector = embed(session, aligned)
    assert session.seen[0].shape == (1, 3, 112, 112)
    assert session.seen[0][0, :, 5, 5].tolist() == list(RED)
    assert vector is not None and np.linalg.norm(vector) == pytest.approx(1)


def test_embed_without_a_usable_answer():
    aligned = np.zeros((112, 112, 3), dtype=np.uint8)
    for value in (0.0, np.nan, np.inf):
        session = FakeSession([], ["fc1"], lambda _, v=value: [np.full((1, 128), v)])
        assert embed(session, aligned) is None
    with pytest.raises(ModelMismatch):
        embed(FakeSession([], ["fc1"], lambda _: [np.ones((1, 512))]), aligned)


def texture(noise: float) -> np.ndarray:
    rng = np.random.default_rng(3)
    return np.clip(rng.normal(128, noise, (112, 112, 3)), 0, 255).astype(np.uint8)


def test_quality_falls_with_size_blur_and_turning():
    front = TEMPLATE * 2
    best = measure_quality(texture(20), front, 300)
    assert best == pytest.approx(1, abs=0.05)
    assert 0.5 < measure_quality(texture(20), front, 45) < best
    assert measure_quality(texture(0), front, 300) == 0  # no detail at all
    turned = front.copy()
    turned[:2, 0] = front[:2, 0].mean() + (front[:2, 0] - front[:2, 0].mean()) * 0.5
    turned[2, 0] += 12
    assert measure_quality(texture(20), turned, 300) < 0.8
    profile = front.copy()
    profile[:2, 0] = front[:2, 0].mean() + (front[:2, 0] - front[:2, 0].mean()) * 0.2
    assert measure_quality(texture(20), profile, 300) == 0


def test_the_face_picture_is_square_and_stays_inside():
    picture = scene(1000, 600, (400, 200, 100, 120))
    out = face_picture(picture, (0.4, 200 / 600, 0.1, 0.2))
    assert out.shape == (160, 160, 3)
    assert out[80, 80].tolist() == list(RED) and out[2, 2].tolist() == list(BLUE)
    corner = face_picture(scene(1000, 600, (0, 0, 100, 120)), (0, 0, 0.1, 0.2))
    assert corner[2, 2].tolist() == list(RED)
    assert face_picture(picture, (0, 0, 1, 1)).shape == (160, 160, 3)


def test_look_at_gives_all_that_is_stored():
    recogniser = FakeSession(
        [1, 3, 112, 112], ["fc1"], lambda batch: [np.arange(1.0, 129.0)[None] * batch.max()]
    )
    picture = scene(2048, 1365, (900, 300, 300, 380))
    (face,) = look_at(red_box_detector([1, 3, 640, 640]), recogniser, picture)
    assert face.vector.shape == (128,) and np.linalg.norm(face.vector) == pytest.approx(1)
    assert face.picture.shape == (160, 160, 3) and 0 <= face.quality <= 1
    assert "vector" not in repr(face) and "picture" not in repr(face)
    nothing = FakeSession([], ["fc1"], lambda batch: [np.zeros((1, 128))])
    assert look_at(red_box_detector([1, 3, 640, 640]), nothing, picture) == []


def test_look_at_with_onnxruntime():
    """Models of the real shape, that always answer the same: two faces, and the red of the first
    128 pixels."""
    out = heads(640, 640, [(100, 100, 100, 120, 0.9), (300, 200, 60, 70, 0.95)])
    detector = model(
        [node("Identity", [f"c_{name}"], [name]) for name in out],
        inputs={"input": (1, 3, 640, 640)},
        outputs={name: value.shape for name, value in out.items()},
        constants={f"c_{name}": value for name, value in out.items()},
    )
    recogniser = model(
        [
            node("Flatten", ["data"], ["flat"], axis=1),
            node("Gather", ["flat", "i"], ["fc1"], axis=1),
        ],
        inputs={"data": (1, 3, 112, 112)},
        outputs={"fc1": (1, 128)},
        constants={"i": np.arange(128)},
    )
    picture = np.full((640, 640, 3), RED, dtype=np.uint8)
    sessions = _open_onnx(detector).raw, _open_onnx(recogniser).raw
    # The second pass gives the same numbers again, for a picture 2.5 times smaller.
    found = look_at(*sessions, picture)
    boxes = [tuple(round(v * 640) for v in face.box) for face in found]
    assert (100, 100, 100, 120) in boxes and (300, 200, 60, 70) in boxes
    assert found[0].vector == pytest.approx(np.full(128, 128**-0.5))
