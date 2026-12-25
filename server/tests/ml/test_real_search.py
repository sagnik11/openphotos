"""The search with the real model and a few pictures that anybody may use. Only in the CI job "ML
models": what it downloads (210 MB) stays on the runner.

The pictures are test images of scikit-image, each CC0, in the public domain, or without known
copyright restrictions by the notes in ``skimage/data/_fetchers.py`` of the same revision, and
photos of NASA in the public domain. How the thresholds and the phrases in the manifest were found:
docs/design/search-and-people.md, section 7.2.
"""

import asyncio
import hashlib
import os
import sys
import time
import uuid
from itertools import combinations
from pathlib import Path
from typing import Any

import make_tag_words
import numpy as np
import pytest
import pyvips

from openphotos.library.similar import Hashed
from openphotos.media.sandbox import SandboxLimits, decode, pixels
from openphotos.ml import files, manifest, siglip, tag_words
from openphotos.ml.index import Block
from openphotos.ml.manifest import Model, ModelFile
from openphotos.ml.search import embed_text, less
from openphotos.ml.sessions import Sessions
from openphotos.ml.shots import group_shots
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
NASA = "https://images-assets.nasa.gov/image/{0}/{0}~large.jpg"
PHOTOS = {  # with their SHA-256
    "dog at training": (
        "KSC-20190710-PH_KLS02_0025",
        "477649e49ade64c594fc0b92900dc00160618ff78dafedd91084cfef54de5296",
    ),
    "dog": (
        "KSC-20190710-PH_KLS02_0017",
        "a722b2e1a3848a671f502606ca56e4e763eb8ebc2fa1fdf09a1a7b29526d9753",
    ),
    "beach": (
        "KSC-20200715-PH-JBS01_0016",
        "fdbb9ca0b2ffcc55cc9755c4a2b862c966a9d7267141fbe9e768fc34ffed296a",
    ),
    "musicians": (
        "201301210005HQ",
        "a143e62e751ab44cc3a0038383025f09d78064d319ab30f8a43a704365bdbbd4",
    ),
    "portrait 1": (
        "NHQ202009150002",
        "791a8b126334b3e2fd21e77af8ec704f304b1e83973e4424ec464ebf9d27cac1",
    ),
    "portrait 2": (
        "iss064e044145",
        "403219067da04c253ca512206b0347aced0a4d26419abddda45fd75393298917",
    ),
    "man and christmas tree": (
        "iss064e013906",
        "a702bee038af73dacd43afc51b70077b4445153c2551034c6a13a395de258d9f",
    ),
    "portrait 3": (
        "jsc2018e083590_alt",
        "15e4cef024e3b04c08c813f7f374d8dc26fc7963dae0e75d544c0b55298b4c47",
    ),
    "two people": (
        "iss061e006798",
        "6ebc183a4e0d5a7359d66e1de7303f659135ed1f103fccdfd165895691ebbd4a",
    ),
    "alligator": (
        "KSC-04pd0050",
        "3843d2de587b1a5e4ce8ce2f775f384b550175f5fa403368c12b6c656140717c",
    ),
}
WANTED = {  # what somebody types, and the picture it is about
    "cat": "chelsea.png",
    "a cat looking at the camera": "chelsea.png",
    "coffee": "coffee.png",
    "cup of coffee on a wooden table": "coffee.png",
    "rocket launch": "rocket.jpg",
    "rocket": "rocket.jpg",
    "galaxies": "hubble_deep_field.jpg",
    "stars in the night sky": "hubble_deep_field.jpg",
    "old coins": "coins.png",
    "man with a tripod": "camera.png",
    "photographer": "camera.png",
    "horse": "horse.png",
    "clock": "clock_motion.png",
    "brick wall": "brick.png",
    "grass": "grass.png",
    "christmas tree": "man and christmas tree",
    "a photo of a christmas tree": "man and christmas tree",
    "a man next to a christmas tree": "man and christmas tree",
    "dog": "dog at training",
    "beach": "beach",
    "sunrise": "beach",
    "alligator": "alligator",
    "street": "musicians",
    "two people": "two people",
}
MEANINGLESS = [
    "asdfghjkl", "qwertz uiop", "xkcd zzyzx", "blorf", "aaaaaaa", "hjkl hjkl", "the of and",
    "lorem ipsum dolor", "wqpfx", "0x3fa9", "kjhg", "zxcv bnm", "jj", "img_4821", "glorptastic",
    "thsi", "vrmmnt", "ooga", "sdf sdf", "qqqq", "fgh", "plugh", "mnbv", "uiop", "trewq", "asd",
]  # fmt: skip
NOWHERE = [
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
    names = {"User-Agent": "search-test/1"}  # NASA refuses clients that do not say what they are
    async with aiohttp.ClientSession(raise_for_status=True, headers=names) as http:
        for name, blob in PICTURES.items():
            async with http.get(SOURCE + name) as answer:
                data = await answer.read()
            found = hashlib.sha1(b"blob %d\0" % len(data) + data, usedforsecurity=False)
            assert found.hexdigest() == blob, name
            out[name] = data
        for name, (ident, digest) in PHOTOS.items():
            async with http.get(NASA.format(ident)) as answer:
                data = await answer.read()
            assert hashlib.sha256(data).hexdigest() == digest, name
            out[name] = data
    return out


async def see(sessions: Sessions, store: MemoryStore, model: Model, original: bytes) -> Any:
    """The vector of a picture, from its 400 px thumbnail as in the ``embed`` job."""
    return (await look(sessions, store, model, original))[0]


async def look(
    sessions: Sessions, store: MemoryStore, model: Model, original: bytes
) -> tuple[Any, int]:
    """The same, and its hash."""
    made = await decode(original, SandboxLimits(), want_preview=False)
    small = next(t.data for t in made.derived.sized if t.name == "thumb_m")
    picture = await pixels(small, SandboxLimits(), width=224, height=224, squash=True)

    async def obtain(file: ModelFile) -> bytes:
        return await files.load(store, file)

    async with sessions.onnx(model.files["image"], obtain) as session:
        given = {session.inputs[0]: siglip.pixel_values([picture])}
        (out,) = await session.run(given, [model.settings["output"]])
    vector = np.asarray(out[0], np.float32)
    assert made.derived.phash is not None
    return vector / np.linalg.norm(vector), made.derived.phash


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
    limits = model.settings["text"]
    weak, strong = limits["weak"], limits["strong"]
    pictures, names = np.stack(list(seen.values())), list(seen)
    good: list[float] = []
    chance: list[float] = []
    wrong: list[str] = []
    print(f"{'':32}   less | after that, * from {weak} and ** from {strong}")
    for text in [*WANTED, *NOWHERE, *MEANINGLESS]:
        raw = (pictures @ (await embed_text(store, model, text, sessions))[0]).astype(np.float32)
        off = less(raw, limits)
        scores = (raw - off).tolist()
        order = sorted(range(len(names)), key=lambda i: -scores[i])
        best = "  ".join(
            f"{names[i][:12]} {scores[i]:.3f}{'*' * ((scores[i] >= weak) + (scores[i] >= strong))}"
            for i in order[:4]
        )
        place = ""
        if text in WANTED:
            at = names.index(WANTED[text])
            good.append(scores[at])
            place = f"#{order.index(at) + 1}"
            if order[0] != at or scores[at] < weak:
                wrong.append(text)
        elif text in MEANINGLESS:
            chance.append(scores[order[0]])
        print(f"{text:32} {off:+.3f} | {place:2} {best}")
    print(f"right: min {min(good):.3f} median {np.median(good):.3f}")
    print(f"without a meaning: {np.mean(np.array(chance) >= weak):.0%} find something")
    assert not wrong
    assert strong <= np.median(good)
    assert max(chance) < strong and np.mean(np.array(chance) >= weak) <= 0.15


async def test_pictures_that_are_alike(
    sessions: Sessions,
    store: MemoryStore,
    model: Model,
    originals: dict[str, bytes],
    seen: Vectors,
) -> None:
    names = list(PICTURES)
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


async def test_similar_shots_of_an_event(
    sessions: Sessions, store: MemoryStore, model: Model
) -> None:
    """Photos of NASA's photographers, from 2018 and 2019, public domain: four runs of 60, evenly
    spaced and fixed before their result was known. ``nasa_shots.txt`` has the id, the capture time,
    the number of the caption and the SHA-256 of each. This notices when the groups change. It is
    too small to say how good they are: docs/design/search-and-people.md, section 7.4, does."""
    import aiohttp

    lines = Path(__file__).with_name("nasa_shots.txt").read_text().splitlines()
    pins = [(ident, int(at), said, digest) for ident, at, said, digest in map(str.split, lines)]
    gate = asyncio.Semaphore(4)
    names = {"User-Agent": "search-test/1"}
    async with aiohttp.ClientSession(raise_for_status=True, headers=names) as http:

        async def one(ident: str, digest: str) -> tuple[Any, int]:
            url = f"https://images-assets.nasa.gov/image/{ident}/{ident}~small.jpg"
            async with gate:
                async with http.get(url) as answer:
                    data = await answer.read()
                assert hashlib.sha256(data).hexdigest() == digest, ident
                return await look(sessions, store, model, data)

        looked = await asyncio.gather(*(one(ident, digest) for ident, _, _, digest in pins))
    ids = [uuid.uuid4() for _ in pins]
    said = {i: caption for i, (_, _, caption, _) in zip(ids, pins, strict=True)}
    photos = [
        Hashed(i, phash, at, None)
        for i, (_, phash), (_, at, _, _) in zip(ids, looked, pins, strict=True)
    ]
    vectors = np.stack([v for v, _ in looked]).astype(np.float16)
    limits = model.settings["shots"]
    found = group_shots(photos, [Block(np.arange(len(ids)), ids, vectors)], limits)
    pairs = [p for g in found.shots for p in combinations(g, 2)]
    near = [
        (a.id, b.id)
        for a, b in combinations(photos, 2)
        if a.taken_s is not None and b.taken_s is not None
        if b.taken_s - a.taken_s <= limits["window"]
    ]
    right = sum(said[a] == said[b] for a, b in pairs)
    chance = sum(said[a] == said[b] for a, b in near)
    print(f"{len(found.shots)} groups, sizes {[len(g) for g in found.shots]}")
    print(f"the same caption: {right} of {len(pairs)} pairs in a group", end=", ")
    print(f"{chance} of {len(near)} pairs that are as close in time")
    # When this was written: 11 groups, and 6 pairs with one caption, of 18 on a processor without
    # VNNI and of 13 on one with it. The 8 bit model rounds differently there.
    assert 8 <= len(found.shots) <= 14
    assert max(len(g) for g in found.shots) <= 6
    assert right >= 4


async def test_the_shipped_words_are_what_the_model_says(
    sessions: Sessions, store: MemoryStore, model: Model
) -> None:
    """``tag_words.npy`` was made from ``tag_words.json`` with this model. Processors round the
    model's small numbers differently, hence not the same to the last digit."""
    words, made = tag_words.shipped(), await make_tag_words.make(store, model, sessions)
    assert words.model == model.model
    lengths = np.linalg.norm(words.vectors, axis=1) * np.linalg.norm(made, axis=1)
    alike = (words.vectors * made).sum(axis=1) / lengths
    worst = np.argsort(alike)[:5]
    print("least alike:", {words.keys[i]: round(float(alike[i]), 4) for i in worst})
    assert alike.min() > 0.98


#: Of what the words could name here. The other dog, the clock and the sea get no suggestion: the
#: limits are for few and right ones.
SUGGESTED = {
    "dog at training": "dog",
    "chelsea.png": "cat",
    "coffee.png": "coffee",
    "horse.png": "horse",
}


async def test_suggested_tags_for_real_pictures(seen: Vectors) -> None:
    """Few, and right. How often they are: measured with many more pictures, section 11."""
    words = tag_words.shipped()
    found: dict[str, list[str]] = {}
    for name, vector in seen.items():
        over = words.vectors @ vector - words.limits
        found[name] = [words.keys[i] for i in np.argsort(-over)[:5] if over[i] >= 0]
        print(f"{name}: {', '.join(found[name]) or '-'}")
    for name, word in SUGGESTED.items():
        assert word in found[name], name
    animals = {"dog", "cat", "bird", "horse", "deer", "rabbit", "sheep", "penguin", "owl"}
    for name in ("portrait 1", "portrait 2", "portrait 3", "two people", "astronaut.png"):
        assert not animals & set(found[name]), name
