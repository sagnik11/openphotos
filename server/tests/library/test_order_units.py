"""The pure parts of the album order: positions and what a move writes."""

import uuid
from decimal import Decimal

import pytest

from openphotos.library.order import AnchorGone, Item, plan_move, positions_between


def D(value: str) -> Decimal:
    return Decimal(value)


@pytest.mark.parametrize(
    ("low", "high", "count"),
    [
        (None, None, 3),
        (None, "1", 2),
        (None, "-4.5", 3),
        ("7", None, 2),
        ("7.25", None, 1),
        ("1", "2", 1),
        ("1", "2", 30),
        ("1", "1000", 5),
        ("1.5", "1.50000000000000000000000000000000000000001", 4),
    ],
)
def test_positions_are_ascending_and_strictly_between(low, high, count) -> None:
    lo = None if low is None else D(low)
    hi = None if high is None else D(high)
    out = positions_between(lo, hi, count)
    assert len(out) == count
    assert all(a < b for a, b in zip(out, out[1:], strict=False))
    assert lo is None or lo < out[0]
    assert hi is None or out[-1] < hi


def test_there_is_always_room() -> None:
    low, high = D("1"), D("2")
    for _ in range(500):
        (high,) = positions_between(low, high, 1)
        assert low < high


ID = [uuid.UUID(int=i) for i in range(1, 9)]


def album(*positions: str | None) -> list[Item]:
    return [Item((ID[i],), None if p is None else D(p), True) for i, p in enumerate(positions)]


def apply(items: list[Item], writes: dict[uuid.UUID, Decimal]) -> list[uuid.UUID]:
    """The order after the writes, by the same rule as the database (ties keep their order)."""
    placed = [(writes.get(i.ids[0], i.position), n, i.ids[0]) for n, i in enumerate(items)]
    placed.sort(key=lambda t: (t[0] is None, t[0] or 0, t[1]))
    return [ident for _, _, ident in placed]


def test_the_first_move_positions_only_what_is_in_front() -> None:
    items = album(None, None, None, None, None)
    count, writes = plan_move(items, {ID[3]}, ID[1])
    assert count == 1
    assert set(writes) == {ID[0], ID[3]}  # the rest stay without a position, after these
    assert apply(items, writes) == [ID[0], ID[3], ID[1], ID[2], ID[4]]


def test_a_move_writes_only_the_moved_rows_once_positioned() -> None:
    items = album("1", "2", "3", "4", "5")
    count, writes = plan_move(items, {ID[4], ID[2]}, ID[0])
    assert count == 2 and set(writes) == {ID[2], ID[4]}
    assert apply(items, writes) == [ID[2], ID[4], ID[0], ID[1], ID[3]]


def test_to_the_end() -> None:
    items = album("1", "2", None, None)
    count, writes = plan_move(items, {ID[0]}, None)
    assert count == 1
    assert apply(items, writes) == [ID[1], ID[2], ID[3], ID[0]]


def test_nothing_to_do_writes_nothing() -> None:
    items = album(None, None, None)
    assert plan_move(items, {ID[0]}, ID[1]) == (0, {})
    assert plan_move(items, {ID[2]}, None) == (0, {})
    assert plan_move(items, {uuid.uuid4()}, ID[1]) == (0, {})


def test_a_missing_or_trashed_anchor_is_gone() -> None:
    items = [Item((ID[0],), None, True), Item((ID[1],), None, False)]
    for anchor in (uuid.uuid4(), ID[1]):
        with pytest.raises(AnchorGone):
            plan_move(items, {ID[0]}, anchor)


def test_a_pair_moves_both_files() -> None:
    items = [*album("1", "2"), Item((ID[5], ID[6]), None, True)]
    count, writes = plan_move(items, {ID[6]}, ID[0])
    assert count == 1
    assert writes[ID[5]] == writes[ID[6]] < 1


def test_equal_positions_are_numbered_again() -> None:
    items = album("1", "2", "2", "3")
    count, writes = plan_move(items, {ID[3]}, ID[2])
    assert count == 1
    assert apply(items, writes) == [ID[0], ID[1], ID[3], ID[2]]
    assert len(set(writes.values())) == 4
