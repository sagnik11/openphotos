"""The search with the real model and a few pictures that anybody may use. Only in the CI job "ML
models": what it downloads (210 MB) stays on the runner.

The pictures are test images of scikit-image. Each is CC0, in the public domain, or without known
copyright restrictions, by the notes in ``skimage/data/_fetchers.py`` of the same revision. The
thresholds and the phrase in the manifest come from the tables that this prints.
"""

import asyncio
import hashlib
import os
import sys
import time
from pathlib import Path
from typing import Any

import numpy as np
import pytest
import pyvips

from openphotos.media.sandbox import SandboxLimits, decode, pixels
from openphotos.ml import files, manifest, siglip
from openphotos.ml.manifest import Model, ModelFile
from openphotos.ml.search import embed_text
from openphotos.ml.sessions import Sessions
from openphotos.storage import MemoryStore

pytestmark = [
    pytest.mark.anyio,
    pytest.mark.skipif(
        os.environ.get("OPENPHOTOS_TEST_REAL_MODELS") != "1", reason="downloads the real models"
    ),
]

SOURCE = (
    "https://raw.githubusercontent.com/scikit-image/scikit-image/"
    "e8a42ba85aaf5fd9322ef9ca51bc21063b22fcae/skimage/data/"
)
PICTURES = {  # with their git blob ids
    "astronaut.png": "834cda0012478c5edc8d43bade96d315dedeaab4",
    "brick.png": "79941ecd6605663c653e03c85b4ca7e59b3c4412",
    "camera.png": "cdb3405d0086639638a13a2c72bfb646060180e2",
    "chelsea.png": "fae212d2befa8926f05d7cf06c799f06b81545ab",
    "clock_motion.png": "3a81bd748692b0c4e3a44199c2c9b872db0e3b73",
    "coffee.png": "f8350bf7e6e22734667f8c86fd230a741370fbcb",
    "coins.png": "f0bebd64c6d8695b90b7a89b236f97947a009f29",
    "grass.png": "ad94f989fb34add3e83a98f2232971106a69afda",
    "gravel.png": "bfc8579aea31cb7728fcd3fcfdfb6a9da9759bec",
    "horse.png": "59f48822efda15f3e71be42bc44cb993cf12bfca",
    "hubble_deep_field.jpg": "50c1b81aea1d565d78741387b5279bbed0ba4ce8",
    "retina.jpg": "f7a8a15333ef4a1db96c70db254c329cbd1fe169",
    "rocket.jpg": "32bdd33960c60d012fc71b5fd80a7ccc24d3b906",
}
WANTED = {  # what somebody types, and the picture it is about
    "cat": "chelsea.png",
    "a cat looking at the camera": "chelsea.png",
    "coffee": "coffee.png",
    "cup of coffee on a wooden table": "coffee.png",
    "rocket launch": "rocket.jpg",
    "astronaut": "astronaut.png",
    "smiling woman": "astronaut.png",
    "galaxies": "hubble_deep_field.jpg",
    "stars in the night sky": "hubble_deep_field.jpg",
    "old coins": "coins.png",
    "man with a tripod": "camera.png",
    "photographer": "camera.png",
    "horse": "horse.png",
    "clock": "clock_motion.png",
    "brick wall": "brick.png",
    "grass": "grass.png",
}
NOWHERE = [
    "dog on a beach",
    "birthday cake",
    "wedding",
    "snow in the mountains",
    "swimming pool",
    "red car",
    "pizza",
    "baby in a stroller",
    "train station",
    "sunset over the sea",
    "football match",
    "flowers",
]
Vectors = dict[str, Any]


@pytest.fixture(scope="module")
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture(scope="module")
def model() -> Model:
    return manifest.pinned()["search"]


@pytest.fixture(scope="module")
def sessions() -> Sessions:
    return Sessions()


@pytest.fixture(scope="module")
async def store(model: Model) -> MemoryStore:
    store = MemoryStore()
    await files.keep(store, list(model.files.values()))
    return store


@pytest.fixture(scope="module")
async def originals() -> dict[str, bytes]:
    import aiohttp

    out: dict[str, bytes] = {}
    async with aiohttp.ClientSession(raise_for_status=True) as http:
        for name, blob in PICTURES.items():
            async with http.get(SOURCE + name) as answer:
                data = await answer.read()
            found = hashlib.sha1(b"blob %d\0" % len(data) + data, usedforsecurity=False)
            assert found.hexdigest() == blob, name
            out[name] = data
    return out


async def see(sessions: Sessions, store: MemoryStore, model: Model, original: bytes) -> Any:
    """The vector of a picture, from its 400 px thumbnail as in the ``embed`` job."""
    made = await decode(original, SandboxLimits(), want_preview=False)
    small = next(t.data for t in made.derived.sized if t.name == "thumb_m")
    picture = await pixels(small, SandboxLimits(), width=224, height=224, squash=True)

    async def obtain(file: ModelFile) -> bytes:
        return await files.load(store, file)

    async with sessions.onnx(model.files["image"], obtain) as session:
        given = {session.inputs[0]: siglip.pixel_values([picture])}
        (out,) = await session.run(given, [model.settings["output"]])
    return np.asarray(out[0]) / np.linalg.norm(np.asarray(out[0], np.float32))


@pytest.fixture(scope="module")
async def seen(
    sessions: Sessions, store: MemoryStore, model: Model, originals: dict[str, bytes]
) -> Vectors:
    return {k: await see(sessions, store, model, v) for k, v in originals.items()}


API = """
import asyncio, sys
from pathlib import Path

import openphotos.api.main
from openphotos.ml import manifest
from openphotos.ml.search import embed_text


class Disk:
    async def get(self, key):
        async def chunks():
            with open(Path(sys.argv[1]) / key.rsplit("/", 1)[-1], "rb") as f:
                while chunk := f.read(1 << 20):
                    yield chunk
        return chunks()


def memory():
    lines = Path("/proc/self/status").read_text().splitlines()
    return {x[:5]: int(x.split()[1]) // 1024 for x in lines if x.startswith(("VmRSS", "VmHWM"))}


async def main():
    before = memory()
    await embed_text(Disk(), manifest.pinned()["search"], "a dog on a beach")
    print(before["VmRSS"], memory()["VmRSS"], memory()["VmHWM"])


asyncio.run(main())
"""


async def test_what_the_first_search_takes_of_the_memory(
    store: MemoryStore, model: Model, tmp_path: Path
) -> None:
    for name in ("text", "tokenizer"):
        file = model.files[name]
        (tmp_path / file.sha256).write_bytes(await files.load(store, file))
    child = await asyncio.create_subprocess_exec(
        sys.executable, "-c", API, str(tmp_path), stdout=asyncio.subprocess.PIPE
    )
    out, _ = await child.communicate()
    before, after, most = map(int, out.split())
    print(f"the api: {before} MiB, with the model for texts {after} MiB, at most {most} MiB")
    assert most - before < 700


async def test_loading_the_model_for_texts_does_not_stop_the_api(
    store: MemoryStore, model: Model
) -> None:
    gaps: list[float] = []

    async def tick() -> None:
        last = time.perf_counter()
        while True:
            await asyncio.sleep(0.002)
            now = time.perf_counter()
            gaps.append(now - last)
            last = now

    watching = asyncio.create_task(tick())
    started = time.perf_counter()
    mine = Sessions()
    await embed_text(store, model, "a dog on a beach", mine)
    first = time.perf_counter() - started
    started = time.perf_counter()
    for _ in range(10):
        await embed_text(store, model, "a dog on a beach", mine)
    each = (time.perf_counter() - started) / 10
    watching.cancel()
    print(f"first {first:.2f} s, then {each * 1000:.0f} ms, longest stop {max(gaps) * 1000:.0f} ms")
    assert max(gaps) < 0.5


async def test_a_text_finds_its_picture(
    sessions: Sessions, store: MemoryStore, model: Model, seen: Vectors
) -> None:
    weak, strong = model.settings["text"]["weak"], model.settings["text"]["strong"]
    pictures, names = np.stack(list(seen.values())), list(seen)
    good: list[float] = []
    bad: list[float] = []
    for text in [*WANTED, *NOWHERE]:
        scores = (pictures @ (await embed_text(store, model, text, sessions))[0]).tolist()
        order = sorted(range(len(names)), key=lambda i: -scores[i])
        best = "  ".join(f"{names[i][:9]} {scores[i]:.3f}" for i in order[:3])
        if text in WANTED:
            at = names.index(WANTED[text])
            good.append(scores[at])
            bad += [s for i, s in enumerate(scores) if i != at]
            print(f"{text:34} #{order.index(at) + 1} {scores[at]:.3f} | {best}")
            assert order[0] == at and scores[at] >= weak, text
        else:
            bad += scores
            print(f"{text:34} --        | {best}")
    print(f"right: min {min(good):.3f} median {np.median(good):.3f}")
    print("wrong: " + " ".join(f"p{p} {np.percentile(bad, p):.3f}" for p in (50, 90, 95, 99, 100)))
    assert max(bad) < strong <= np.median(good)
    assert np.mean(np.array(bad) >= weak) < 0.05


async def test_pictures_that_are_alike(
    sessions: Sessions,
    store: MemoryStore,
    model: Model,
    originals: dict[str, bytes],
    seen: Vectors,
) -> None:
    names = list(seen)
    others = sorted(
        ((float(seen[a] @ seen[b]), a, b) for i, a in enumerate(names) for b in names[:i]),
        reverse=True,
    )
    print("different:", [(round(s, 3), a, b) for s, a, b in others[:12]])
    print("median", round(float(np.median([s for s, *_ in others])), 3))
    weak, strong = model.settings["similar"]["weak"], model.settings["similar"]["strong"]
    assert others[0][0] < strong
    assert sum(s >= weak for s, *_ in others) <= 3  # brick, grass and gravel, in grey
    for name in ("chelsea.png", "coffee.png", "rocket.jpg", "astronaut.png"):
        image: Any = pyvips.Image.new_from_buffer(originals[name], "")
        w, h = image.width, image.height
        changed = {
            "cropped": image.crop(w // 6, h // 6, w * 2 // 3, h * 2 // 3),
            "half": image.crop(0, 0, w // 2, h),
            "mirrored": image.fliphor(),
            "darker": (image * 0.5).cast("uchar"),
            "grey": image.colourspace("b-w"),
        }
        scores = {
            k: float(seen[name] @ await see(sessions, store, model, v.pngsave_buffer()))
            for k, v in changed.items()
        }
        print(name, {k: round(v, 3) for k, v in scores.items()})
        assert min(scores.values()) >= strong
