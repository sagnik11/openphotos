"""Text in photos with the pinned models. Only in the CI job "ML models", which installs the fonts.

50 made-up screenshots and documents, some of them photographed at an angle (``textkit.py``), go
through the preview that the server makes, as in the ``text`` stage. The numbers that chose the
models and the size are in docs/design/search-and-people.md, section 3.
"""

import os
import time
from collections import Counter
from typing import Any

import numpy as np
import pytest
import textkit

from openphotos.media.sandbox import SandboxLimits, decode, pixels
from openphotos.ml import files, manifest, text_lines
from openphotos.ml.manifest import ModelFile
from openphotos.ml.sessions import Sessions
from openphotos.ml.words import words

pytestmark = [
    pytest.mark.anyio,
    pytest.mark.skipif(
        os.environ.get("OPENPHOTOS_TEST_REAL_MODELS") != "1", reason="downloads the real models"
    ),
]


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


async def _obtain(file: ModelFile) -> bytes:
    return await files.fetch(file)


async def _preview(original: bytes) -> Any:
    made = await decode(original, SandboxLimits())
    assert made.derived.preview is not None
    picture = await pixels(made.derived.preview, SandboxLimits(), width=2048, height=2048)
    return np.frombuffer(picture.rgb, np.uint8).reshape(picture.height, picture.width, 3)


async def test_the_words_of_fifty_screenshots_and_documents_are_read() -> None:
    model, sessions = manifest.pinned()["text"], Sessions()
    rules, found, wanted, seconds = text_lines.Rules.of(model.settings), 0, 0, 0.0
    async with (
        sessions.onnx(model.files["find"], _obtain) as finder,
        sessions.onnx(model.files["read"], _obtain) as reader,
        sessions.use(model.files["letters"], _obtain, text_lines.letters) as known,
    ):
        pages = textkit.fifty()
        assert len(pages) == 50
        for page in pages:
            picture = await _preview(page.image.pngsave_buffer())
            started = time.perf_counter()
            places = text_lines.find(finder.raw, picture, rules)
            lines = text_lines.read(reader.raw, picture, places, known, rules)
            seconds += time.perf_counter() - started
            there = Counter(w for line in lines for w in words(line.text))
            expected = Counter(w for line in page.lines for w in words(line) if len(w) > 1)
            right = sum(min(n, there[w]) for w, n in expected.items())
            found, wanted = found + right, wanted + sum(expected.values())
            print(f"{page.name}: {right} of {sum(expected.values())} words, {len(lines)} lines")
            assert right >= 0.85 * sum(expected.values()), page.name
    print(f"{found} of {wanted} words ({found / wanted:.3f}), {seconds / len(pages):.2f} s a page")
    assert found >= 0.97 * wanted
