"""The search without a database: what the model gets, the comparison, and the decoder's pixels."""

import asyncio
import uuid
from dataclasses import replace
from typing import Any

import numpy as np
import pytest
import tinysearch

from openphotos.media.sandbox import Picture
from openphotos.ml import index as ix
from openphotos.ml import siglip
from openphotos.ml.manifest import pinned
from openphotos.ml.search import embed_text, less
from openphotos.ml.sessions import Sessions
from openphotos.storage import MemoryStore

pytestmark = pytest.mark.anyio

A, B, C = (uuid.UUID(int=i) for i in (1, 2, 3))


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


async def _bucket() -> MemoryStore:
    store = MemoryStore()
    for name, data in tinysearch.FILES.items():
        await store.put(tinysearch.PINNED[name].key, data)
    return store


# --- What the model gets --------------------------------------------------------------------------


def test_pixels_become_colours_from_minus_one_to_one() -> None:
    red = bytes([255, 0, 0]) * (224 * 224)
    values = siglip.pixel_values([Picture(224, 224, red)])
    assert values.shape == (1, 3, 224, 224) and values.dtype == np.float32
    assert [float(values[0, c].mean()) for c in range(3)] == [1.0, -1.0, -1.0]


def test_text_is_made_plain_cut_and_filled_up() -> None:
    class Letters:
        def encode(self, text: str, *, add_special_tokens: bool) -> Any:
            assert not add_special_tokens
            return type("Encoding", (), {"ids": [ord(c) for c in text] + [siglip.END]})

    assert siglip.plain("  A Dog,\n on   the BEACH! ") == "a dog on the beach"
    short, long = siglip.input_ids(Letters(), ["Ab!", "x" * 100])
    assert short.tolist() == [97, 98] + [siglip.END] * 62
    assert long.tolist() == [120] * 63 + [siglip.END]


async def test_a_text_becomes_a_vector_with_the_model_from_the_bucket() -> None:
    store, sessions = await _bucket(), Sessions(0)
    vector = await embed_text(store, tinysearch.MODEL, "Green!", sessions)
    assert vector.shape == (1, 3)
    assert np.allclose(vector, np.array([[-1, 1, -1]]) / np.sqrt(3))
    await asyncio.sleep(0.05)
    assert sessions.loaded == 0


async def test_several_phrases_become_one_vector() -> None:
    store, sessions = await _bucket(), Sessions(0)
    settings = {**tinysearch.MODEL.settings, "phrases": ["{}", "white {}"]}
    vector = await embed_text(store, replace(tinysearch.MODEL, settings=settings), "red", sessions)
    assert np.allclose(vector, np.array([[1, 0, 0]]), atol=1e-6)  # of (1, -1, -1) and (1, 1, 1)


async def test_that_it_is_a_photo_is_not_said_twice() -> None:
    store, sessions = await _bucket(), Sessions(0)
    for text in ("red", "A photo of red", "pictures of red", "the image of red"):
        vector = await embed_text(store, tinysearch.MODEL, text, sessions)
        assert np.allclose(vector * np.sqrt(3), [[1, -1, -1]]), text


# --- The comparison -------------------------------------------------------------------------------


def _block(*rows: tuple[int, uuid.UUID, tuple[float, float]]) -> ix.Block:
    return ix.Block(
        np.array([r[0] for r in rows], np.int64),
        [r[1] for r in rows],
        np.array([r[2] for r in rows], np.float16),
    )


def _index(*blocks: ix.Block) -> ix.VectorIndex:
    index = ix.VectorIndex()
    index._held[A] = ix.Held(blocks=list(blocks))  # pyright: ignore[reportPrivateUsage]
    return index


async def test_an_asset_counts_with_its_best_part_and_the_floor_holds() -> None:
    index = _index(
        _block((1, A, (1, 0)), (2, B, (0, 1))), _block((3, B, (0.8, 0.6)), (4, C, (-1, 0)))
    )
    query = np.array([[1, 0]], np.float32)
    found = await index.nearest([A], query, floor=-0.5, limit=10)
    assert [i for i, _ in found] == [A, B] and found[1][1] == pytest.approx(0.8, abs=1e-3)
    assert [i for i, _ in await index.nearest([A], query, floor=0.9, limit=10)] == [A]
    assert [i for i, _ in await index.nearest([A], query, floor=-2, limit=1)] == [A]
    some = await index.nearest([A], query, floor=-2, limit=10, among=[B, C], apart_from=C)
    assert [i for i, _ in some] == [B]
    assert await index.nearest([B], query, floor=-2, limit=10) == []  # another library

    # What all have in common is taken off, also with a part and a filter that leave little.
    off = await index.nearest([A], query, floor=0.5, limit=10, less=lambda s: float(s.mean()))
    assert [i for i, _ in off] == [A, B] and off[0][1] == pytest.approx(1 - 0.2, abs=1e-3)
    assert not await index.nearest([A], query, floor=0.5, limit=10, among=[B], less=lambda _: 0.4)

    # Those that the caller may not see count only when that is allowed.
    seen: list[int] = []

    def count(scores: Any) -> float:
        seen.append(len(scores))
        return 0.0

    for among, everything in (([B], True), ([B], False), ([], False)):
        await index.nearest(
            [A], query, floor=0, limit=9, among=among, less=count, less_from_all=everything
        )
    assert seen == [4, 2]

    two = index.of(A, B)
    assert two is not None and two.shape == (2, 2)
    assert index.of(A, uuid.UUID(int=9)) is None and index.of(B, A) is None


def test_what_a_text_has_in_common_with_everything_counts_against_it() -> None:
    limits = pinned()["search"].settings["text"]

    def passes(best: float, others: float, size: int) -> bool:
        scores = np.full(size, others, np.float32)
        scores[0] = best
        return best - less(scores, limits) >= limits["weak"]

    assert passes(0.02, -0.035, 28)  # "christmas tree", and the picture of somebody beside one
    assert not passes(0.06, 0.025, 28)  # "asdf"
    assert passes(0.085, 0.08, 28)  # "beach", when all pictures are of a beach
    assert passes(0.05, 0.0, 150) and not passes(0.05, 0.0, 5000)  # the best of so many


def test_rows_that_are_gone_leave_and_blocks_are_merged() -> None:
    blocks = [_block((1, A, (1, 0)), (2, B, (0, 1))), _block((3, C, (1, 1)))]
    left = ix._without(blocks, {1, 3})  # pyright: ignore[reportPrivateUsage]
    assert [(b.seqs.tolist(), b.ids) for b in left] == [([2], [B])]
    assert left[0].matrix.tolist() == [[0, 1]]
    (one,) = ix._merged(blocks)  # pyright: ignore[reportPrivateUsage]
    assert one.seqs.tolist() == [1, 2, 3] and one.ids == [A, B, C]
    assert one.matrix.dtype == np.float16 and one.matrix.shape == (3, 2)


async def test_memory_is_freed_after_a_while_without_a_search() -> None:
    index = ix.VectorIndex(idle_seconds=0.05)
    index._use(A).blocks = [_block((1, A, (1, 0)))]  # pyright: ignore[reportPrivateUsage]
    assert index.bytes == 4
    await asyncio.sleep(0.3)
    assert index.bytes == 0


async def test_the_library_searched_longest_ago_makes_room() -> None:
    index = ix.VectorIndex(max_bytes=8)
    held = []
    for library in (A, B, C):
        one = index._use(library)  # pyright: ignore[reportPrivateUsage]
        one.blocks = [_block((1, A, (1, 0)))]
        one.used = float(library.int)
        held.append(one)
    index._make_room(held[2])  # pyright: ignore[reportPrivateUsage]
    assert [len(h.blocks) for h in held] == [0, 1, 1]
