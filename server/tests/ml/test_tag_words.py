"""The shipped words of suggested tags, and what is made of them, without a database or a model."""

import asyncio
import json
import time
import uuid
from functools import partial
from pathlib import Path

import numpy as np
import pytest

from openphotos.ml import manifest, suggest, tag_words
from openphotos.ml.index import Block, Held, VectorIndex
from openphotos.ml.suggest import LeftOut, gather, match
from openphotos.ml.tag_words import TagWords, Word, spelled

CLIENT = Path(__file__).parents[3] / "src" / "i18n" / "locales" / "en.tagwords.json"


def test_the_shipped_words_belong_to_the_pinned_model() -> None:
    """Another model needs the file and the limits anew: ``tests/ml/make_tag_words.py``."""
    words, model = tag_words.shipped(), manifest.pinned()["search"]
    assert words.model == model.model
    assert words.vectors.shape == (len(words.words), model.dim)
    assert 100 <= len(words.words) <= 150
    assert np.isfinite(words.vectors).all()
    # Less what they have in common, and no two are the same.
    assert np.abs(words.vectors.mean(axis=0)).max() < 1e-3
    lengths = np.linalg.norm(words.vectors, axis=1)
    alike = (words.vectors @ words.vectors.T) / np.outer(lengths, lengths)
    assert (alike - np.eye(len(lengths))).max() < 0.97
    assert ((words.limits > 0) & (words.limits < 0.2)).all()


def test_each_name_means_one_word() -> None:
    words = tag_words.shipped()
    names = [(spelled(name), key) for key, word in words.words.items() for name in word.names]
    assert all(name for name, _ in names)
    assert len({name for name, _ in names}) == len(names)
    assert words.by_name[spelled("OCEAN")] == "sea"


def test_the_client_has_a_name_for_each_word() -> None:
    """In the same order, so that what is new is easy to see for translators."""
    given = json.loads(CLIENT.read_text(encoding="utf-8"))["tagword"]
    assert given == {key: word.names[0] for key, word in tag_words.shipped().words.items()}


@pytest.mark.parametrize(
    ("a", "b"),
    [("Hot-air balloon", "hot air  balloon"), ("Café", "cafe"), ("SNOW", "Snow")],
)
def test_the_same_name_in_another_spelling(a: str, b: str) -> None:
    assert spelled(a) == spelled(b)


# --- Comparing, with made-up vectors ----------------------------------------------------------

WORDS = TagWords(
    "made-up.1",
    {"a": Word(("A",), "a", 0.5), "b": Word(("B",), "b", 0.5), "c": Word(("C",), "c", 0.5)},
    np.eye(3, 4, dtype=np.float32),
)


def block(*rows: tuple[uuid.UUID, tuple[float, ...]]) -> Block:
    return Block(
        np.arange(len(rows)), [i for i, _ in rows], np.array([v for _, v in rows], np.float16)
    )


def plain(found: dict[str, np.ndarray]) -> dict[str, list[uuid.UUID]]:
    return {k: [uuid.UUID(bytes=i.ljust(16, b"\0")) for i in v.tolist()] for k, v in found.items()}


def test_the_photos_of_each_word_the_likeliest_first() -> None:
    # An id may end with a zero byte, which NumPy leaves out of a string of bytes.
    p, q, r, video = uuid.UUID(int=1 << 64), uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    parts = [
        match(WORDS, block((p, (0.6, 0.5, 0, 0)), (video, (0.55, 0, 0, 0)), (r, (0, 0.49, 0, 1)))),
        match(WORDS, block((q, (0.8, 0, 0, 0)), (video, (0.9, 0, 0, 0)))),
    ]
    assert plain(gather(WORDS, parts, (), LeftOut())) == {"a": [video, q, p], "b": [p]}
    assert plain(gather(WORDS, parts, {"a"}, LeftOut())) == {"b": [p]}
    without = LeftOut(video.bytes, {"a": [q.bytes, r.bytes], "b": [p.bytes]})
    assert plain(gather(WORDS, parts, (), without)) == {"a": [p]}
    assert suggest.Suggested(WORDS, suggest.Known(set(), {}), gather(WORDS, parts, (), LeftOut()),
                             True).of("a", 3) == [video, q, p]  # fmt: skip
    assert gather(WORDS, [], (), LeftOut()) == {}
    assert match(WORDS, block()).ids.tolist() == []


def test_each_block_is_compared_once() -> None:
    index, library = VectorIndex(), uuid.uuid4()
    seen: list[int] = []

    def work(some: Block) -> int:
        seen.append(len(some.ids))
        return len(some.ids)

    async def ask(what: object) -> list[int]:
        return await index.from_each(library, what, work)

    async def run() -> None:
        assert await ask(1) == []
        one, two = (block((uuid.uuid4(), (0, 0, 0, 1.0))) for _ in range(2))
        held = index._held[library] = Held()  # pyright: ignore[reportPrivateUsage]
        held.blocks = [one]
        what, other = object(), object()
        assert await ask(what) == [1]
        assert await ask(what) == [1]
        held.blocks = [one, two]
        assert await ask(what) == [1, 1]
        assert len(seen) == 2
        await ask(other)
        assert len(seen) == 4
        index.clear()
        assert await ask(what) == []

    asyncio.run(run())


def test_a_hundred_thousand_photos() -> None:
    """With the shipped words, and a third of the photos over some limit."""
    words = tag_words.shipped()
    rng = np.random.default_rng(1)
    dim = words.vectors.shape[1]
    blocks: list[Block] = []
    for _ in range(4):
        matrix = rng.normal(size=(25_000, dim)).astype(np.float32)
        matrix[::3] += 25 * words.vectors[rng.integers(0, len(words.words), len(matrix[::3]))]
        matrix /= np.linalg.norm(matrix, axis=1, keepdims=True)
        ids = [uuid.UUID(int=i) for i in rng.integers(1 << 62, size=len(matrix)).tolist()]
        blocks.append(Block(np.arange(len(ids)), ids, matrix.astype(np.float16)))
    begun = time.perf_counter()
    parts = [match(words, some) for some in blocks]
    compared = time.perf_counter() - begun
    hidden = b"".join(i.bytes for i in blocks[0].ids[:20_000])
    begun = time.perf_counter()
    found = partial(gather, words, parts, ())(LeftOut(hidden))
    gathered = time.perf_counter() - begun
    pairs = sum(len(p.ids) for p in parts)
    print(f"compared in {compared:.2f} s, gathered in {gathered:.2f} s: {pairs} pairs")
    assert pairs > 20_000
    assert sum(len(ids) for ids in found.values()) < pairs
    # The runner is slow and shares its processors; on one of its own this is under 2 s.
    assert compared < 10
    assert gathered < 2
