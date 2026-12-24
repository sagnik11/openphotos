"""From a face that was found to what is stored of it: a quality, 128 numbers and a small picture.

The numbers come from SFace (OpenCV Zoo, ``face_recognition_sface_2021dec.onnx``), as
``cv::FaceRecognizerSF`` uses it (``modules/objdetect/src/face_recognize.cpp``): the face is
turned and scaled so that its five landmarks lie on a fixed template of 112 x 112, and goes in as
1 x 3 x 112 x 112, float32, **RGB** (the detector wants BGR), 0 to 255 as it is. Two faces are
compared by the cosine of their vectors, which is the dot product once they have length 1.
"""

import math
from dataclasses import dataclass, field

import numpy as np

from openphotos.ml.faces_detect import (
    DetectRules,
    ModelMismatch,
    Session,
    detect,
    side_at_1024,
)
from openphotos.ml.faces_image import Floats, Matrix, Pixels, cut, inverse, similarity, warp

ALIGNED_SIDE = 112
VECTOR_SIZE = 128
PICTURE_SIDE = 160
PICTURE_MARGIN = 1.4  # side of the face picture, in sides of the box

TEMPLATE = np.array(
    [
        [38.2946, 51.6963],
        [73.5318, 51.5014],
        [56.0252, 71.7366],
        [41.5493, 92.3655],
        [70.7299, 92.2041],
    ]
)
# On the template: the distance between the eyes over that from the eyes to the mouth.
_STRAIGHT = 0.866


@dataclass(frozen=True)
class Face:
    box: tuple[float, float, float, float]  # x, y, width, height, 0 to 1 on the upright picture
    score: float  # of the detector
    quality: float  # 0 to 1
    # 128 numbers, length 1. Biometric: never in a log, an error or an answer, so not in a repr.
    vector: Floats = field(repr=False)
    picture: Pixels = field(repr=False)  # 160 x 160


def align(picture: Pixels, landmarks: Matrix) -> Pixels | None:
    """The face at 112 x 112, or None when the landmarks (in pixels) make no sense."""
    matrix = similarity(landmarks, TEMPLATE)
    if matrix is None:
        return None
    return warp(picture, inverse(matrix), ALIGNED_SIDE, ALIGNED_SIDE)


def embed(session: Session, aligned: Pixels) -> Floats | None:
    """128 numbers of length 1, or None when the model gives nothing usable."""
    batch = aligned.transpose(2, 0, 1)[None].astype(np.float32)
    answer = session.run(None, {session.get_inputs()[0].name: batch})
    vector = np.asarray(answer[0], dtype=np.float32).reshape(-1)
    if vector.size != VECTOR_SIZE:
        raise ModelMismatch("the face recogniser's output")
    length = float(np.linalg.norm(vector))
    if not math.isfinite(length) or length < 1e-6:
        return None
    return vector / length


def _between(value: float, low: float, high: float) -> float:
    return min(1.0, max(0.0, (value - low) / (high - low)))


def measure_quality(aligned: Pixels, landmarks: Matrix, side: float) -> float:
    """How much a face says, 0 to 1: large, sharp and seen from the front.

    ``side`` is the shorter side of the box (``side_at_1024``), ``landmarks`` are in pixels. A face
    that fails completely in one of the three gets 0. The limits are first guesses, not measured.
    """
    large = _between(math.log2(max(side, 1.0)), math.log2(20), math.log2(160))

    grey = aligned.astype(np.float32) @ np.array([0.299, 0.587, 0.114], dtype=np.float32)
    grey = grey[20:104, 20:92]  # without most of the background
    # The variance of the Laplacian.
    edges = (
        grey[:-2, 1:-1] + grey[2:, 1:-1] + grey[1:-1, :-2] + grey[1:-1, 2:] - 4 * grey[1:-1, 1:-1]
    )
    sharp = _between(math.log(float(edges.var()) + 1), math.log(15), math.log(250))

    right_eye, left_eye, nose = landmarks[0], landmarks[1], landmarks[2]
    eyes, mouth = (right_eye + left_eye) / 2, (landmarks[3] + landmarks[4]) / 2
    apart = float(np.linalg.norm(left_eye - right_eye))
    down = float(np.linalg.norm(mouth - eyes))
    if apart < 1e-6 or down < 1e-6:
        return 0.0
    # Turned away, the eyes come closer together and the nose leaves their middle.
    aside = abs(float((nose - eyes) @ (left_eye - right_eye))) / apart**2
    front = _between(apart / down / _STRAIGHT, 0.3, 0.8) * (1 - _between(aside, 0.1, 0.5))
    return float(np.cbrt(large * sharp * front))


def face_picture(picture: Pixels, box: tuple[float, float, float, float]) -> Pixels:
    """160 x 160: the face and a little around it, moved rather than cut off at an edge."""
    height, width = picture.shape[:2]
    x, y, w, h = box[0] * width, box[1] * height, box[2] * width, box[3] * height
    side = min(max(w, h) * PICTURE_MARGIN, width, height)
    left = min(max(x + w / 2 - side / 2, 0.0), width - side)
    top = min(max(y + h / 2 - side / 2, 0.0), height - side)
    return cut(picture, (left, top, side, side), PICTURE_SIDE, PICTURE_SIDE)


def look_at(
    detector: Session, recogniser: Session, picture: Pixels, rules: DetectRules | None = None
) -> list[Face]:
    """All that is stored of the faces in one picture, the largest first."""
    size = np.array([picture.shape[1], picture.shape[0]], dtype=np.float64)
    faces: list[Face] = []
    for found in detect(detector, picture, rules):
        landmarks = found.landmarks * size
        aligned = align(picture, landmarks)
        vector = None if aligned is None else embed(recogniser, aligned)
        if aligned is None or vector is None:
            continue
        side = side_at_1024(found.box[2] * size[0], found.box[3] * size[1], picture)
        faces.append(
            Face(
                box=found.box,
                score=found.score,
                quality=measure_quality(aligned, landmarks, side),
                vector=vector,
                picture=face_picture(picture, found.box),
            )
        )
    return faces
