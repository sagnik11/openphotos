"""Two models in miniature, in the shape of PP-OCR, that read coloured blocks on black: each letter
is a colour. They know the letters of "invoice", and a space. Made up here, no download."""

from collections.abc import Sequence

import numpy as np
import pyvips
import tinyonnx

from openphotos.ml.manifest import Model, ModelFile

BLOCK = 24  # pixels, the sides of a letter
#: Red, green, blue. Black is nothing, and the last one is the space.
LETTERS = {
    "i": (1, 0, 0),
    "n": (0, 0, 1),
    "v": (0, 1, 0),
    "o": (1, 0, 1),
    "c": (0, 1, 1),
    "e": (1, 1, 0),
    " ": (1, 1, 1),
}


def page(*lines: str) -> bytes:
    """A picture with these lines, a lossless file. No letter twice in a row: they would be one."""
    width = BLOCK * (2 + max([len(line) for line in lines], default=20))
    picture = np.zeros((BLOCK * (1 + 3 * max(1, len(lines))), width, 3), np.uint8)
    for row, line in enumerate(lines):
        top = BLOCK * (1 + 3 * row)
        for at, letter in enumerate(line, start=1):
            colour = [255 * c for c in LETTERS[letter]]
            picture[top : top + BLOCK, at * BLOCK : (at + 1) * BLOCK] = colour
    return pyvips.Image.new_from_array(picture, interpretation="srgb").webpsave_buffer(
        lossless=True
    )


def _find() -> bytes:
    """What is not black is text."""
    return tinyonnx.model(
        [
            tinyonnx.node("ReduceMean", ["x"], ["mean"], axes=[1], keepdims=1),
            tinyonnx.node("Sigmoid", ["mean"], ["chance"]),
        ],
        inputs={"x": ("n", 3, "h", "w")},
        outputs={"chance": ("n", 1, "h", "w")},
    )


def _read() -> bytes:
    """At each step of 8 pixels the colour that is the nearest. The input is blue first."""
    colours: Sequence[tuple[int, ...]] = [(0, 0, 0), *LETTERS.values()]
    table = np.array([[2 * b - 1, 2 * g - 1, 2 * r - 1] for r, g, b in colours], np.float32)
    return tinyonnx.model(
        [
            tinyonnx.node(
                "AveragePool", ["x"], ["steps"], kernel_shape=[16, 8], strides=[48, 8], pads=[0] * 4
            ),
            tinyonnx.node("Reshape", ["steps", "shape"], ["flat"]),
            tinyonnx.node("Transpose", ["flat"], ["each"], perm=[0, 2, 1]),
            tinyonnx.node("MatMul", ["each", "table"], ["score"]),
            tinyonnx.node("Softmax", ["score"], ["y"], axis=2),
        ],
        inputs={"x": ("n", 3, 48, "w")},
        outputs={"y": ("n", "steps", len(colours))},
        constants={"table": 4 * table.T, "shape": np.array([0, 3, -1], np.int64)},
    )


FILES = {
    "find": _find(),
    "read": _read(),
    "letters": "PostProcess:\n  character_dict:\n{}".format(
        "".join(f"  - {letter}\n" for letter in LETTERS if letter != " ")
    ).encode(),
}
PINNED: dict[str, ModelFile] = {k: tinyonnx.pinned(v, f"text-{k}") for k, v in FILES.items()}
BY_HASH = {PINNED[k].sha256: v for k, v in FILES.items()}
MODEL = Model(
    "tiny-text.1", 0, PINNED, {"pixel": 0.2, "patch": 0.2, "grow": 0.0, "thinnest": 3, "sure": 0.5}
)
