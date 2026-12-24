"""The pinned model files themselves. Only in the CI job "ML models": this downloads 250 MB."""

import hashlib
import os

import numpy as np
import pytest

from openphotos.ml import files, manifest
from openphotos.ml.manifest import ModelFile
from openphotos.ml.sessions import Sessions

pytestmark = [
    pytest.mark.anyio,
    pytest.mark.skipif(
        os.environ.get("OPENPHOTOS_TEST_REAL_MODELS") != "1", reason="downloads the real models"
    ),
]

# What the code that uses them relies on: inputs, and outputs with their last dimension.
EXPECTED = {
    ("search", "image"): ({"pixel_values": (1, 3, 224, 224)}, {"pooler_output": 768}),
    ("search", "text"): ({"input_ids": (1, 64)}, {"pooler_output": 768}),
    ("people", "detect"): ({"input": (1, 3, 640, 640)}, {"cls_8": 1, "bbox_32": 4, "kps_16": 10}),
    ("people", "embed"): ({"data": (1, 3, 112, 112)}, {"fc1": 128}),
}
PINNED = [
    pytest.param(feature, name, id=f"{feature}-{name}")
    for feature, model in manifest.pinned().items()
    for name in model.files
]


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.mark.parametrize(("feature", "name"), PINNED)
async def test_a_pinned_file_is_what_it_says_and_runs(feature: str, name: str) -> None:
    file = manifest.pinned()[feature].files[name]

    async def obtain(file: ModelFile) -> bytes:
        data = await files.fetch(file)
        if name == "tokenizer":
            # Its page publishes no SHA-256, unlike those of the others, but this: git's own id.
            blob = hashlib.sha1(b"blob %d\0" % len(data) + data, usedforsecurity=False)
            assert blob.hexdigest() == "b6feda4c1249e1ddccc9405e39ebe1ca4c1e091d"
        return data

    sessions = Sessions()
    if name == "tokenizer":
        async with sessions.tokenizer(file, obtain) as tokenizer:
            assert len(tokenizer.encode("a dog on a beach").ids) > 5
        return
    inputs, outputs = EXPECTED[feature, name]
    async with sessions.onnx(file, obtain) as session:
        assert session.inputs == list(inputs)
        kind = np.int64 if name == "text" else np.float32
        given = {k: np.ones(shape, kind) for k, shape in inputs.items()}
        out = await session.run(given, list(outputs))
        assert [o.shape[-1] for o in out] == list(outputs.values())
        assert all(np.isfinite(o).all() for o in out)
