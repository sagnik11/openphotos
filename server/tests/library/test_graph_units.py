"""Nodes and links from counted groups (OP-058), without a database."""

import random
from collections import Counter
from datetime import datetime, timedelta

import pytest

from openphotos.library import graph
from openphotos.library.graph import Graph, Row, build


def counted(times: list[datetime], *, camera: str | None = "Z 8", place: int | None = None):
    """As the statement groups them over a short span: by quarter of an hour."""
    quarters: dict[datetime, list[datetime]] = {}
    for t in sorted(times):
        at = t.replace(minute=t.minute // 15 * 15, second=0, microsecond=0)
        quarters.setdefault(at, []).append(t)
    return [Row(v[0], v[-1], place, camera, len(v), len(v)) for v in quarters.values()]


def shoot(rng: random.Random, start: str, minutes: int, photos: int) -> list[datetime]:
    begin = datetime.fromisoformat(start)
    return [begin + timedelta(seconds=rng.uniform(0, 60 * minutes)) for _ in range(photos)]


def first_trip() -> list[datetime]:
    """A new library: one trip of nine days with one camera, and nothing else yet."""
    rng = random.Random(7)
    plan = [
        ("2030-06-01T16:05", 25, 14),
        ("2030-06-01T20:10", 20, 9),
        ("2030-06-02T10:30", 70, 41),
        ("2030-06-02T15:20", 15, 12),
        ("2030-06-02T19:45", 30, 17),
        ("2030-06-03T14:10", 5, 6),
        ("2030-06-05T09:15", 50, 28),
        ("2030-06-05T13:40", 12, 11),
        ("2030-06-05T21:00", 25, 15),
        ("2030-06-06T17:05", 20, 21),
        ("2030-06-08T11:00", 80, 44),
        ("2030-06-08T18:30", 20, 19),
        ("2030-06-09T08:20", 40, 23),
    ]
    return sorted(t for start, minutes, n in plan for t in shoot(rng, start, minutes, n))


def show(found: Graph) -> None:
    print(f"\n{found.total} photos, by {found.unit}")
    for n in sorted(found.nodes, key=lambda n: (n.first, n.type != "time")):
        print(f"  {n.type:6} {n.key:17} {n.count:4}  {n.first:%H:%M}-{n.last:%H:%M}")
    for e in sorted(found.edges, key=lambda e: (e.a, e.b)):
        print(f"  {e.a[1]} -- {e.b[1]}  {e.count}  {e.strength:.2f}")
    print("  everywhere:", [(n.type, n.key, n.count) for n in found.everywhere])


def test_a_new_library() -> None:
    times = first_trip()
    found = build(counted(times), {"trip": counted(times[:-5])})  # the album has nearly all
    show(found)
    assert (found.unit, found.total) == ("day", 260)
    assert Counter(n.type for n in found.nodes) == {"time": 7, "event": 10}
    assert {(n.type, n.key) for n in found.everywhere} == {("camera", "Z 8"), ("album", "trip")}
    for n in found.nodes:
        a, b = n.fields["taken_from"], n.fields["taken_to"]
        assert n.count == sum(a <= t < b for t in times), n


@pytest.mark.parametrize(
    ("days", "unit"), [(1, "day"), (62, "day"), (63, "month"), (1098, "month"), (1099, "year")]
)
def test_the_unit_follows_the_span(days: int, unit: str) -> None:
    first = datetime(2030, 1, 1, 12)
    assert graph.time_unit(first, first + timedelta(days=days - 1)) == unit
