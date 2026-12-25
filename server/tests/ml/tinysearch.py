"""A search model in miniature, in the shape of SigLIP: a picture is its mean colour, and it knows
the words red, green, blue and white. Made up here, no download."""

import json

import numpy as np
import tinyonnx

from openphotos.ml.manifest import Model, ModelFile
from openphotos.ml.siglip import TOKENS

WORDS = {
    "red": (1.0, -1.0, -1.0),
    "green": (-1.0, 1.0, -1.0),
    "blue": (-1.0, -1.0, 1.0),
    "white": (1.0, 1.0, 1.0),
}


def _image() -> bytes:
    return tinyonnx.model(
        [tinyonnx.node("ReduceMean", ["pixel_values"], ["pooler_output"], axes=[2, 3], keepdims=0)],
        inputs={"pixel_values": ("n", 3, 224, 224)},
        outputs={"pooler_output": ("n", 3)},
    )


def _text() -> bytes:
    """The colour of the first word."""
    table = np.array([(0.1, 0.1, 0.2), (0.1, 0.2, 0.1), *WORDS.values()], np.float32)
    return tinyonnx.model(
        [
            tinyonnx.node("Gather", ["input_ids", "first"], ["word"], axis=1),
            tinyonnx.node("Gather", ["table", "word"], ["pooler_output"], axis=0),
        ],
        inputs={"input_ids": ("n", TOKENS)},
        outputs={"pooler_output": ("n", 3)},
        constants={"first": np.array(0, np.int64), "table": table},
        types={"input_ids": "int64"},
    )


def _tokenizer() -> bytes:
    vocabulary = {"<unk>": 0, "</s>": 1, **{word: i + 2 for i, word in enumerate(WORDS)}}
    return json.dumps(
        {
            "version": "1.0",
            "truncation": None,
            "padding": None,
            "added_tokens": [],
            "normalizer": None,
            "pre_tokenizer": {"type": "Whitespace"},
            "post_processor": None,
            "decoder": None,
            "model": {"type": "WordLevel", "vocab": vocabulary, "unk_token": "<unk>"},
        }
    ).encode()


FILES = {"image": _image(), "text": _text(), "tokenizer": _tokenizer()}
PINNED: dict[str, ModelFile] = {k: tinyonnx.pinned(v, k) for k, v in FILES.items()}
BY_HASH = {PINNED[k].sha256: v for k, v in FILES.items()}
MODEL = Model(
    "tiny-colours.1",
    3,
    PINNED,
    {
        "output": "pooler_output",
        "phrases": ["{}"],
        "text": {"weak": 0.3, "strong": 0.9},
        "similar": {"weak": 0.5, "strong": 0.95},
        "shots": {"same": 0.9, "window": 600},
    },
)
