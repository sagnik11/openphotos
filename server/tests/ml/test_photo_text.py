"""The parts of text in photos that need no database: what a query finds, how much is kept, sealing,
and the made-up models that ``library/test_text.py`` uses."""

import uuid
from typing import Any

import numpy as np
import onnxruntime as ort
import pytest
import tinytext

from openphotos.crypto.errors import AuthError
from openphotos.crypto.keks import Kek, KekKind
from openphotos.crypto.vectors import VectorKind, VectorSealer
from openphotos.media.sandbox import SandboxLimits, pixels
from openphotos.ml import manifest, photo_text, text_lines
from openphotos.ml.photo_text import TextIndex, searchable

pytestmark = pytest.mark.anyio

LIBRARY = uuid.uuid4()


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


def holding(*texts: str, max_bytes: int = 10**6) -> tuple[TextIndex, Any, list[uuid.UUID]]:
    index, ids = TextIndex(max_bytes=max_bytes), [uuid.uuid4() for _ in texts]
    held = index._use(LIBRARY)  # pyright: ignore[reportPrivateUsage]
    for seq, (asset_id, text) in enumerate(zip(ids, texts, strict=True)):
        held.put(seq, asset_id, searchable(text))
    return index, held, ids


@pytest.mark.parametrize(
    ("query", "found"),
    [
        ("invoice 4711", True),
        ("INVO", True),  # the beginning of a word
        ("4711 invoice", True),
        ("voice", False),  # the middle of one
        ("invoice 4712", False),  # all of them
        ("muller", True),
        ("MÜLLER", True),
        ("Mu\u0308ller", True),
        ("1.234,50", True),
        ("a", True),  # a word here
        ("m", False),  # one letter is not the beginning of everything
        ("東京", True),  # written without spaces: anywhere
        ("京駅", True),
        ("駅東", False),
        ("%", False),
        ("  ", False),
    ],
)
async def test_what_a_query_finds(query: str, found: bool) -> None:
    index, _, ids = holding("INVOICE No. 4711\nDear Müller, a total of 1.234,50 €", "", "新東京駅")
    wanted = ids[2:] if not query.isascii() and query[0] in "東京駅" else ids[:1]
    assert await index.find(LIBRARY, query) == (wanted if found else [])
    assert await index.find(uuid.uuid4(), query) == []


async def test_what_does_not_fit_goes_the_oldest_first() -> None:
    index, held, ids = holding(*["word " * 100] * 5, max_bytes=2000)
    other = index._use(uuid.uuid4())  # pyright: ignore[reportPrivateUsage]
    other.put(1, uuid.uuid4(), "x" * 1000)
    assert index._full(held)  # pyright: ignore[reportPrivateUsage]
    assert other.bytes == 0
    assert [asset for asset, _ in held.photos.values()] == ids[2:]
    assert held.bytes == index.bytes <= 2000
    assert not index._full(held)  # pyright: ignore[reportPrivateUsage]


async def test_what_was_read_shows_nowhere_by_accident() -> None:
    _, held, _ = holding("a secret")
    assert "secret" not in repr(held)
    line = text_lines.Line(text_lines.Place(0, 0, 1, 1, 0), 1.0, "a secret")
    assert "secret" not in repr(line)


def test_a_text_opens_only_for_its_photo_and_as_a_text() -> None:
    sealer, photo = VectorSealer(Kek.generate(KekKind.LIBRARY, LIBRARY, 1)), uuid.uuid4()
    sealed = photo_text.seal(sealer, photo, "m.1", ["Müller", "4711"])
    assert b"4711" not in sealed
    where = {"kind": VectorKind.TEXT, "row_id": photo, "model": "m.1"}
    assert sealer.open(sealed, **where).decode() == "Müller\n4711"
    for wrong in ({"kind": VectorKind.ASSET}, {"row_id": uuid.uuid4()}, {"model": "m.2"}):
        with pytest.raises(AuthError):
            sealer.open(sealed, **{**where, **wrong})


def test_the_rules_of_the_manifest_are_the_ones_that_were_measured() -> None:
    model = manifest.pinned()["text"]
    assert text_lines.Rules.of(model.settings) == text_lines.Rules(patch=0.4)
    assert {file.licence for file in model.files.values()} == {"Apache-2.0"}


@pytest.mark.parametrize("lines", [[], ["invoice"], ["nice voice", "once"], ["o", "invoice i"]])
async def test_the_made_up_models_read_what_is_there(lines: list[str]) -> None:
    picture = await pixels(tinytext.page(*lines), SandboxLimits(), width=2048, height=2048)
    array = np.frombuffer(picture.rgb, np.uint8).reshape(picture.height, picture.width, 3)
    finder, reader = (ort.InferenceSession(tinytext.FILES[n]) for n in ("find", "read"))
    rules = text_lines.Rules.of(tinytext.MODEL.settings)
    places = text_lines.find(finder, array, rules)
    known = text_lines.letters(tinytext.FILES["letters"])
    assert len(places) == len(lines)
    assert [line.text for line in text_lines.read(reader, array, places, known, rules)] == lines
