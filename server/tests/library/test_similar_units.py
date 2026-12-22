"""Grouping photos that look alike (OP-066), without a database."""

import random
import time
import uuid

from openphotos.library import similar
from openphotos.library.similar import Hashed, group_similar

SCENE = 0x0F1E2D3C4B5A6978
OTHER = 0xF0A1B2C3D4E5968F


def flip(phash: int, *bits: int) -> int:
    for bit in bits:
        phash ^= 1 << bit
    return phash


def photo(phash: int, taken_s: int | None = 0, review: uuid.UUID | None = None) -> Hashed:
    return Hashed(uuid.uuid4(), phash, taken_s, review)


def groups(*photos: Hashed) -> list[list[int]]:
    """The groups, as positions in ``photos``."""
    at = {p.id: i for i, p in enumerate(photos)}
    return [[at[i] for i in g] for g in group_similar(photos)]


def test_a_burst_is_one_group_and_another_scene_is_not_in_it() -> None:
    burst = [photo(flip(SCENE, *range(n)), n) for n in range(0, similar.NEAR + 1, 5)]
    assert groups(*burst, photo(OTHER, 11)) == [[0, 1, 2]]


def test_the_limits_of_near_and_of_the_window() -> None:
    near = flip(SCENE, *range(0, 60, 6))
    assert (near ^ SCENE).bit_count() == similar.NEAR
    assert groups(photo(SCENE), photo(near, 120)) == [[0, 1]]
    assert groups(photo(SCENE), photo(near, 121)) == []
    assert groups(photo(SCENE), photo(flip(near, 1), 5)) == []


def test_the_window_runs_from_the_last_photo_of_the_group() -> None:
    a_minute_apart = [photo(flip(SCENE, n, n + 20, n + 40, n + 41), n * 60) for n in range(5)]
    assert groups(*a_minute_apart) == [[0, 1, 2, 3, 4]]


def test_a_copy_is_found_whenever_it_was_taken() -> None:
    copy = flip(SCENE, 3, 20, 40)
    year = 365 * 86400
    assert groups(photo(SCENE), photo(OTHER, 100), photo(copy, year)) == [[0, 2]]
    assert groups(photo(SCENE, None), photo(copy, None)) == [[0, 1]]
    assert groups(photo(SCENE), photo(flip(copy, 50), year)) == []


def test_every_difference_of_three_bits_is_found() -> None:
    rng = random.Random(66)
    for _ in range(500):
        copy = flip(SCENE, *rng.sample(range(64), similar.COPY))
        assert groups(photo(SCENE, None), photo(copy, None)) == [[0, 1]]


def test_a_copy_of_any_member_joins_only_if_it_is_near_the_first() -> None:
    edge = flip(SCENE, *range(0, 60, 6))
    copy = flip(edge, 1, 2)
    assert groups(photo(SCENE, 0), photo(edge, 5), photo(copy, 10**6)) == [[0, 1]]
    closer = flip(edge, 0, 6)
    assert groups(photo(SCENE, 0), photo(edge, 5), photo(closer, 10**6)) == [[0, 1, 2]]


def test_a_slow_change_does_not_join_what_has_nothing_in_common() -> None:
    timelapse = [photo(flip(SCENE, *range(n)), n * 10) for n in range(40)]
    found = groups(*timelapse)
    assert sorted(i for g in found for i in g) == list(range(40))
    for group in found:
        first = timelapse[group[0]].phash
        assert all((timelapse[i].phash ^ first).bit_count() <= similar.NEAR for i in group)


def test_pictures_without_structure_are_compared_in_time_only() -> None:
    for blank in (0, flip(0, 5), (1 << 64) - 1):
        assert groups(photo(blank, 0), photo(blank, 10**6)) == []
        assert groups(photo(blank, None), photo(blank, None)) == []
        assert groups(photo(blank, 0), photo(blank, 3)) == [[0, 1]]


def test_signed_hashes_are_the_same_bits() -> None:
    assert groups(photo(OTHER, 0), photo(OTHER - (1 << 64), 1)) == [[0, 1]]


def test_a_kept_group_stays_away_until_a_photo_joins_it() -> None:
    kept, later = uuid.uuid4(), uuid.uuid4()
    a, b = photo(SCENE, 0, kept), photo(SCENE, 1, kept)
    assert groups(a, b) == []
    assert groups(a, b, photo(SCENE, 2)) == [[0, 1, 2]]
    assert groups(a, photo(SCENE, 1, later)) == [[0, 1]]


def test_groups_are_the_latest_first_and_no_larger_than_a_request() -> None:
    old = [photo(SCENE, n) for n in range(similar.MAX_GROUP + 3)]
    new = [photo(OTHER, 10**6), photo(OTHER, 10**6 + 1)]
    found = group_similar([*old, *new])
    assert [len(g) for g in found] == [2, 3, similar.MAX_GROUP]


def test_100_000_photos_are_quick_also_when_they_are_all_alike() -> None:
    rng = random.Random(1)
    n = 100_000
    # A year of bursts of four, a library without any dates, and one where every photo has the
    # same first piece and the same minute: the worst case for both searches.
    bursts: list[Hashed] = []
    for i in range(n // 4):
        base = rng.getrandbits(64)
        bursts += [photo(flip(base, *rng.sample(range(64), 4)), i * 300 + k) for k in range(4)]
    undated = [photo(rng.getrandbits(64), None) for _ in range(n)]
    crowded = [photo(rng.getrandbits(48) << 16 | 0xABCD, 0) for _ in range(n)]
    for name, photos in (("bursts", bursts), ("undated", undated), ("crowded", crowded)):
        started = time.perf_counter()
        found = group_similar(photos)
        seconds = time.perf_counter() - started
        print(f"{name}: {seconds:.2f} s, {len(found)} groups")
        assert seconds < 20, name  # about 1 to 2 s; room for a busy runner
        if name == "bursts":
            assert len(found) > n // 4 * 0.95
