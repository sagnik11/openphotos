"""Similar shots (OP-066), without a database: vectors that look alike, and the time between."""

import random
import time
import tracemalloc
import uuid
from itertools import count

import numpy as np

from openphotos.library import similar
from openphotos.library.similar import Hashed
from openphotos.ml import shots
from openphotos.ml.index import Block

LIMITS = {"same": 0.9, "window": 600}
COPIES = 0x0F1E2D3C4B5A6978
_other = count(1)


def looks(degrees: float) -> np.ndarray:
    """A scene is an angle; 25 degrees apart are 0.906 alike."""
    a = np.deg2rad(degrees)
    return np.array([np.cos(a), np.sin(a), 0], np.float32)


def photo(taken_s: int | None, phash: int | None = None, review: uuid.UUID | None = None) -> Hashed:
    """Without a ``phash`` it is unlike every other."""
    own = random.Random(next(_other)).getrandbits(64)
    return Hashed(uuid.uuid4(), own if phash is None else phash, taken_s, review)


def index(photos: list[Hashed], vectors: list[np.ndarray | None]) -> list[Block]:
    """In two blocks, in an order that is not the timeline's."""
    rows = [(p.id, v) for p, v in zip(photos, vectors, strict=True) if v is not None][::-1]
    half = len(rows) // 2
    return [
        Block(
            np.arange(len(part)),
            [i for i, _ in part],
            np.stack([v for _, v in part]).astype(np.float16),
        )
        for part in (rows[:half], rows[half:])
        if part
    ]


def find(*given: tuple[Hashed, float | None]) -> tuple[list[list[int]], list[list[int]], int]:
    photos = [p for p, _ in given]
    blocks = index(photos, [None if d is None else looks(d) for _, d in given])
    found = shots.group_shots(photos, blocks, LIMITS)
    at = {p.id: i for i, p in enumerate(photos)}
    return (
        [[at[i] for i in g] for g in found.near],
        [[at[i] for i in g] for g in found.shots],
        found.unseen,
    )


def test_a_series_is_one_group_and_what_else_was_taken_then_is_not_in_it() -> None:
    near, series, unseen = find(
        (photo(0), 0), (photo(60), 80), (photo(200), 10), (photo(500), 5), (photo(550), None)
    )
    assert (near, series, unseen) == ([], [[0, 2, 3]], 1)


def test_the_same_scene_at_another_time_is_another_group() -> None:
    evening, next_day = [(photo(t), 0) for t in (0, 300)], [(photo(t), 0) for t in (90000, 90300)]
    assert find(*evening, *next_day)[1] == [[2, 3], [0, 1]]
    assert find((photo(0), 0), (photo(600), 0))[1] == [[0, 1]]
    assert find((photo(0), 0), (photo(601), 0))[1] == []
    # The window runs from the last photo of the series.
    assert find(*((photo(t * 400), 0) for t in range(5)))[1] == [[0, 1, 2, 3, 4]]


def test_a_series_does_not_wander_off() -> None:
    _, series, _ = find(*((photo(n * 10), n * 9) for n in range(20)))
    assert len(series) > 1
    assert all(max(g) - min(g) < 7 for g in series)


def test_without_a_capture_time_nothing_is_a_shot() -> None:
    assert find((photo(None), 0), (photo(None), 0)) == ([], [], 0)


def test_nearly_identical_photos_stay_what_they_are_unless_the_series_has_more() -> None:
    copies = [(photo(t, COPIES), 0) for t in (0, 1)]
    assert find(*copies) == ([[0, 1]], [], 0)
    assert find(*copies, (photo(9), 70)) == ([[0, 1]], [], 0)
    # One question about one scene, not two.
    assert find(*copies, (photo(9), 10)) == ([], [[0, 1, 2]], 0)


def test_a_copy_goes_where_its_picture_goes() -> None:
    year = 365 * 86400
    found = find(
        (photo(0, COPIES), 0),
        (photo(9), 10),
        (photo(year, COPIES), 0),  # an edit, saved a year later
        (photo(year + 9), 0),  # like it, but the series ended a year ago
    )
    assert found == ([], [[0, 1, 2]], 0)
    # The same without a date, and before smart search has looked at the copy.
    assert find((photo(0, COPIES), 0), (photo(9), 10), (photo(None, COPIES), 0))[1] == [[0, 1, 2]]
    assert find((photo(0, COPIES), 0), (photo(9), 10), (photo(year, COPIES), None)) == (
        [],
        [[0, 1, 2]],
        1,
    )


def test_a_kept_series_stays_away_until_a_photo_joins_it() -> None:
    kept, before = uuid.uuid4(), uuid.uuid4()
    three = [(photo(t, None, kept), 0) for t in (0, 10, 20)]
    assert find(*three) == ([], [], 0)
    assert find(*three, (photo(30), 0))[1] == [[0, 1, 2, 3]]
    assert find(*three, (photo(30, None, before), 0))[1] == [[0, 1, 2, 3]]
    # Kept as a series, two of it that are nearly identical do not come back by themselves.
    assert find(*((photo(t, COPIES, kept), 0) for t in (0, 1)), *three[2:]) == ([], [], 0)
    # Kept as nearly identical: the series is another question.
    assert find(*((photo(t, COPIES, kept), 0) for t in (0, 1)), (photo(9), 0))[1] == [[0, 1, 2]]


def test_a_group_is_no_larger_than_a_request() -> None:
    n = similar.MAX_GROUP + 5
    _, series, _ = find(*((photo(t), 0) for t in range(n)))
    assert [len(g) for g in series] == [5, similar.MAX_GROUP]


def test_100_000_photos_are_quick_and_take_little_memory() -> None:
    n, dim = 100_000, 768
    rng = np.random.default_rng(66)
    scenes = rng.normal(size=(n // 10, dim)).astype(np.float32)
    noise = rng.normal(size=(1000, dim)).astype(np.float32) * 0.3
    # Ten shots of a scene in a minute, the next scene five minutes later; and everything taken in
    # one minute, each unlike the others, which compares every photo with as many series as it may.
    times = {"series": lambda i: i // 10 * 300 + i % 10 * 6, "crowded": lambda _: 0}
    for name, taken in times.items():
        photos = [photo(taken(i)) for i in range(n)]
        made: list[Block] = []
        for start in range(0, n, 10_000):
            which = np.arange(start, start + 10_000)
            if name == "series":
                part = scenes[which // 10] + noise[which % 1000]
            else:
                part = rng.normal(size=(len(which), dim)).astype(np.float32)
            part /= np.linalg.norm(part, axis=1, keepdims=True)
            ids = [p.id for p in photos[start : start + 10_000]]
            made.append(Block(which, ids, part.astype(np.float16)))
        started = time.perf_counter()
        found = shots.group_shots(photos, made, LIMITS)
        seconds = time.perf_counter() - started
        tracemalloc.start()
        shots.group_shots(photos[:20_000], made[:2], LIMITS)
        _, most = tracemalloc.get_traced_memory()
        tracemalloc.stop()
        print(f"{name}: {seconds:.2f} s, {len(found.shots)} groups, {most >> 20} MiB for a fifth")
        assert seconds < 40, name  # room for a busy runner
        assert most < 100 * 1024 * 1024, name  # the vectors alone would take 59 as float32
        if name == "series":
            assert len(found.shots) == n // 10
