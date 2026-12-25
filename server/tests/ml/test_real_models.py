"""The pinned model files themselves. Only in the CI job "ML models": this downloads 280 MB."""

import asyncio
import hashlib
import os
import sys
from pathlib import Path

import numpy as np
import pytest

from openphotos.ml import files, manifest
from openphotos.ml.manifest import ModelFile
from openphotos.ml.sessions import Sessions
from openphotos.ml.text_lines import letters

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
    if feature == "text":  # test_real_text.py uses them
        if name == "letters":
            async with sessions.use(file, obtain, letters) as known:
                assert len(known) == 18708
        else:
            async with sessions.onnx(file, obtain) as session:
                assert (len(session.inputs), len(session.outputs)) == (1, 1)
        return
    inputs, outputs = EXPECTED[feature, name]
    async with sessions.onnx(file, obtain) as session:
        assert session.inputs == list(inputs)
        kind = np.int64 if name == "text" else np.float32
        given = {k: np.ones(shape, kind) for k, shape in inputs.items()}
        out = await session.run(given, list(outputs))
        assert [o.shape[-1] for o in out] == list(outputs.values())
        assert all(np.isfinite(o).all() for o in out)


WORKER = """
import asyncio, sys
from pathlib import Path

import numpy as np

import openphotos.worker
from openphotos.media.sandbox import Picture
from openphotos.ml import manifest, siglip, text_lines
from openphotos.ml.faces_embed import embed, look_at
from openphotos.ml.sessions import Sessions


async def obtain(file):
    return (Path(sys.argv[1]) / file.sha256).read_bytes()


def memory():
    lines = Path("/proc/self/status").read_text().splitlines()
    return {x[:5]: int(x.split()[1]) // 1024 for x in lines if x.startswith(("VmRSS", "VmHWM"))}


async def main():
    before, sessions, models = memory()["VmRSS"], Sessions(), manifest.pinned()
    search, people, text = (models[f].files for f in ("search", "people", "text"))
    rules = text_lines.Rules.of(models["text"].settings)
    lines = [text_lines.Place(1024, 10 + 7 * i, 90 + 6 * i, 14, 0) for i in range(280)]
    grain = np.random.default_rng(1)
    after = []
    for _ in range(12):  # one job after the other, as the worker does it; all models stay
        async with sessions.onnx(search["image"], obtain) as image:
            small = Picture(224, 224, grain.bytes(224 * 224 * 3))
            for _ in range(3):
                await image.run({image.inputs[0]: siglip.pixel_values([small])})
        async with (
            sessions.onnx(people["detect"], obtain) as detector,
            sessions.onnx(people["embed"], obtain) as recogniser,
        ):
            frames = [grain.integers(0, 256, (2048, 2048, 3), np.uint8) for _ in range(3)]

            def looks():
                for frame in frames:
                    look_at(detector.raw, recogniser.raw, frame)
                    for _ in range(20):
                        embed(recogniser.raw, frame[:112, :112])

            await asyncio.to_thread(looks)
            frames.clear()
        async with (
            sessions.onnx(text["find"], obtain) as finder,
            sessions.onnx(text["read"], obtain) as reader,
            sessions.use(text["letters"], obtain, text_lines.letters) as known,
        ):
            page = grain.integers(0, 256, (2048, 2048, 3), np.uint8)

            def reads():
                text_lines.find(finder.raw, page, rules)
                text_lines.read(reader.raw, page, lines, known, rules)

            await asyncio.to_thread(reads)
        after.append(memory()["VmRSS"])
    print(before, after[0], after[5], after[-1], memory()["VmHWM"])


asyncio.run(main())
"""


async def test_what_the_features_take_of_the_memory_of_the_worker(tmp_path: Path) -> None:
    """The largest there is: three frames of 2048 x 2048 with 20 faces in each, and a page
    of 280 lines, again and again."""
    pinned = manifest.pinned()
    for file in (
        pinned["search"].files["image"],
        *pinned["people"].files.values(),
        *pinned["text"].files.values(),
    ):
        (tmp_path / file.sha256).write_bytes(await files.fetch(file))
    child = await asyncio.create_subprocess_exec(
        sys.executable, "-c", WORKER, str(tmp_path), stdout=asyncio.subprocess.PIPE
    )
    out, _ = await child.communicate()
    assert child.returncode == 0
    before, first, middle, last, most = map(int, out.split())
    print(
        f"the worker: {before} MiB, with all models {first} MiB after the first photo, "
        f"{middle} MiB after six, {last} MiB after twelve, at most {most} MiB"
    )
    assert most < 2048  # without the decoder, which is a process of its own
    assert last - middle < 64  # it does not grow with the photos
