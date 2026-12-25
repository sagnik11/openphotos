"""The model files: pinned, checked, fetched once, loaded when needed and dropped again."""

import asyncio
import json
import re
import subprocess
import sys
from collections.abc import AsyncIterator

import numpy as np
import pytest
import tinyonnx

from openphotos.ml import files, manifest
from openphotos.ml.manifest import ModelFile
from openphotos.ml.sessions import Sessions, from_bucket
from openphotos.storage import MemoryStore

pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


DATA = tinyonnx.doubler()
FILE = tinyonnx.pinned(DATA)


class Source:
    """Where a model comes from, with a count of who asked."""

    def __init__(self, data: bytes = DATA) -> None:
        self.data, self.asked = data, 0

    async def _chunks(self) -> AsyncIterator[bytes]:
        for i in range(0, len(self.data), 7):
            yield self.data[i : i + 7]

    async def __call__(self, file: ModelFile) -> bytes:
        self.asked += 1
        return await files.checked(file, self._chunks(), "its source")


def test_every_file_is_pinned() -> None:
    models = manifest.pinned()
    assert set(models) == {"search", "people", "text"}
    source = re.compile(r"https://huggingface\.co/[^/]+/[^/]+/resolve/[0-9a-f]{40}/.+")
    for model in models.values():
        for file in model.files.values():
            assert source.fullmatch(file.url)
            assert re.fullmatch(r"[0-9a-f]{64}", file.sha256) and file.size > 1000
            assert file.sha256 != "0" * 64
            assert file.licence in ("Apache-2.0", "MIT")
            assert file.key == f"models/{file.sha256}"


async def test_a_model_is_fetched_once_and_then_read_from_the_bucket() -> None:
    store, source = MemoryStore(), Source()
    told: list[int] = []

    async def fetching() -> None:
        told.append(source.asked)

    for _ in range(2):
        got = await files.obtain(store, FILE, source=source, fetching=fetching)
        assert got == DATA
    assert (source.asked, told) == (1, [0])
    assert [o.key async for o in store.list("")] == [FILE.key]
    assert await files.present(store, [FILE])


@pytest.mark.parametrize("data", [DATA + b"x", DATA[:-1], DATA[:-1] + b"x", b""])
async def test_other_bytes_than_the_pinned_ones_are_refused(data: bytes) -> None:
    store = MemoryStore()
    with pytest.raises(files.ModelDamaged):
        await files.obtain(store, FILE, source=Source(data))
    assert [o.key async for o in store.list("")] == []
    assert not await files.present(store, [FILE])


async def test_a_damaged_copy_in_the_bucket_is_replaced_by_the_worker_only() -> None:
    store = MemoryStore()
    with pytest.raises(files.ModelMissing):
        await files.load(store, FILE)
    await store.put(FILE.key, DATA[:-1] + b"x")
    with pytest.raises(files.ModelDamaged):
        await files.load(store, FILE)
    source = Source()
    assert await files.obtain(store, FILE, source=source) == DATA
    assert source.asked == 1
    assert await files.load(store, FILE) == DATA


async def test_a_model_is_shared_and_leaves_when_nobody_uses_it() -> None:
    store = MemoryStore()
    await store.put(FILE.key, DATA)
    sessions, loads = Sessions(idle_seconds=0.05), 0

    async def obtain(file: ModelFile) -> bytes:
        nonlocal loads
        loads += 1
        return await from_bucket(store)(file)

    async def double(value: float) -> float:
        async with sessions.onnx(FILE, obtain) as session:
            assert (session.inputs, session.outputs) == (["x"], ["y"])
            (out,) = await session.run({"x": np.array([value], np.float32)})
            return float(out[0])

    assert await asyncio.gather(*(double(v) for v in (1, 2, 3))) == [2, 4, 6]
    assert (loads, sessions.loaded) == (1, 1)
    async with sessions.onnx(FILE, obtain):
        await asyncio.sleep(0.2)
        assert sessions.loaded == 1  # in use
    await asyncio.sleep(0.2)
    assert sessions.loaded == 0
    before = loads
    assert await double(4) == 8
    assert loads == before + 1


async def test_a_model_that_cannot_be_had_is_asked_for_again() -> None:
    sessions, store = Sessions(), MemoryStore()
    for _ in range(2):
        with pytest.raises(files.ModelMissing):
            async with sessions.onnx(FILE, from_bucket(store)):
                pass
    await store.put(FILE.key, DATA)
    async with sessions.onnx(FILE, from_bucket(store)):
        assert sessions.loaded == 1


def test_the_libraries_are_imported_only_when_a_model_is_used() -> None:
    code = (
        "import json, sys, openphotos.api.main, openphotos.worker\n"
        "from openphotos.jobs.registry import load_handlers\n"
        "load_handlers()\n"
        "print(json.dumps([m for m in ('onnxruntime', 'tokenizers') if m in sys.modules]))"
    )
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert json.loads(done.stdout) == []
