"""The graph (OP-058): what the photos of a filter have in common, as nodes and links.

One statement counts the photos by time, place and camera; everything here is worked out from
those groups, so no table has to be kept up to date. A node is a value of the shared filter
(``openphotos.library.filters``) and a link is two of them together: opening either in the
timeline shows exactly ``count`` photos. ``Node.fields`` holds the filter fields it stands for.

* **Time** is days, months or years, by how long the photos span.
* **Events** come from the capture times alone, since many cameras have no GPS. Over a short span
  they are the sessions of a day: photos with no gap of ``SESSION_GAP`` between them. Over a
  longer one they are runs of busy days, compared with the usual day around them.
* **What nearly every photo has** (the only camera, the album with everything) links to all and
  says nothing. It is in ``Graph.everywhere``, not in the picture.
"""

from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any, NamedTuple

SHORT_DAYS = 62  # up to this span, days and sessions
MONTHS_DAYS = 3 * 366  # up to this one, months; then years
SESSION_GAP = timedelta(hours=2)
LEAST = 5  # photos in an event, or on a busy day
FACTOR = 2.0  # a busy day has this many times the photos of the usual day around it
REACH = 45  # days on either side that are "around it"
LONGEST = 31  # days in an event; a longer run is cut at its quietest day
EVERYWHERE = 0.9  # of the photos
MAX_NODES, MAX_EDGES = 150, 600
DETAIL = {1: (5, 5), 2: (3, 8), 3: (2, 12)}  # least photos of a link, links per node

DAY = timedelta(days=1)
MINUTE = timedelta(minutes=1)

Name = tuple[str, str]  # a node's type and key


class Row(NamedTuple):
    """Photos of one stretch of time (15 minutes over a short span, else a day) that share the
    rest. ``dated``: those of the whole scope with a real capture time, whatever the filter."""

    first: datetime
    last: datetime
    place: int | None
    camera: str | None
    count: int
    dated: int


class Node(NamedTuple):
    type: str
    key: str
    count: int
    first: datetime
    last: datetime
    fields: dict[str, Any]


class Edge(NamedTuple):
    a: Name
    b: Name
    count: int
    strength: float


class Span(NamedTuple):
    start: datetime
    end: datetime  # exclusive


@dataclass
class Graph:
    total: int
    unit: str
    nodes: list[Node] = field(default_factory=list)
    edges: list[Edge] = field(default_factory=list)
    everywhere: list[Node] = field(default_factory=list)
    more: dict[str, int] = field(default_factory=dict)


# --- Time -------------------------------------------------------------------------------------


def time_unit(first: datetime, last: datetime) -> str:
    days = (last.date() - first.date()).days + 1
    return "day" if days <= SHORT_DAYS else "month" if days <= MONTHS_DAYS else "year"


def sessions(rows: Iterable[Row]) -> list[Span]:
    """Photos with no gap of ``SESSION_GAP`` between them. To the minute, as the filter has it."""
    found: list[tuple[datetime, datetime, int]] = []
    for row in sorted((r for r in rows if r.dated), key=lambda r: r.first):
        if found and row.first - found[-1][1] < SESSION_GAP:
            first, last, n = found[-1]
            found[-1] = (first, max(last, row.last), n + row.dated)
        else:
            found.append((row.first, row.last, row.dated))
    return [
        Span(a.replace(second=0, microsecond=0), b.replace(second=0, microsecond=0) + MINUTE)
        for a, b, n in found
        if n >= LEAST
    ]


def busy_days(per_day: Mapping[date, int]) -> list[Span]:
    """Runs of days that stand out from the usual day around them. One quieter day may be in
    between. Days before the first photo and after the last do not count as quiet ones."""
    if not per_day:
        return []
    lo, hi = min(per_day), max(per_day)
    sums = [0]
    for n in range((hi - lo).days + 1):
        sums.append(sums[-1] + per_day.get(lo + n * DAY, 0))

    def usual(day: date) -> float:
        at = (day - lo).days
        a, b = max(0, at - REACH), min(len(sums) - 1, at + REACH + 1)
        return (sums[b] - sums[a]) / (b - a)

    runs: list[tuple[date, date]] = []
    for day in sorted(per_day):
        if per_day[day] < max(LEAST, FACTOR * usual(day)):
            continue
        if runs and (day - runs[-1][1]).days <= 2:
            runs[-1] = (runs[-1][0], day)
        else:
            runs.append((day, day))

    def cut(a: date, b: date) -> list[tuple[date, date]]:
        if (b - a).days < LONGEST:
            return [(a, b)]
        inner = [a + n * DAY for n in range(1, (b - a).days)]
        quiet = min(inner, key=lambda d: (per_day.get(d, 0), d))
        return [*cut(a, quiet - DAY), *cut(quiet, b)]

    return [Span(_midnight(x), _midnight(y + DAY)) for a, b in runs for x, y in cut(a, b)]


def _midnight(day: date) -> datetime:
    return datetime.combine(day, datetime.min.time())


def _time(moment: datetime, unit: str) -> tuple[str, dict[str, Any]]:
    """The key of the day, month or year, and its filter fields. Years and months are one list of
    alternatives in the filter, so each clears the other."""
    if unit == "day":
        start = _midnight(moment.date())
        return moment.date().isoformat(), {"taken_from": start, "taken_to": start + DAY}
    if unit == "month":
        key = f"{moment:%Y-%m}"
        return key, {"years": [], "months": [key]}
    return str(moment.year), {"years": [moment.year], "months": []}


# --- Nodes and links --------------------------------------------------------------------------


class _Tally:
    def __init__(self) -> None:
        self.count: Counter[Name] = Counter()
        self.first: dict[Name, datetime] = {}
        self.last: dict[Name, datetime] = {}
        self.fields: dict[Name, dict[str, Any]] = {}
        self.pairs: Counter[tuple[Name, Name]] = Counter()

    def add(self, name: Name, fields: dict[str, Any], row: Row) -> None:
        self.count[name] += row.count
        self.first[name] = min(self.first.get(name, row.first), row.first)
        self.last[name] = max(self.last.get(name, row.last), row.last)
        self.fields[name] = fields

    def node(self, name: Name) -> Node:
        return Node(*name, self.count[name], self.first[name], self.last[name], self.fields[name])


def _names(row: Row, unit: str, events: Sequence[Span]) -> list[tuple[Name, dict[str, Any]]]:
    key, fields = _time(row.first, unit)
    out: list[tuple[Name, dict[str, Any]]] = [(("time", key), fields)]
    for span in events:
        if span.start <= row.first < span.end:
            within = {"taken_from": span.start, "taken_to": span.end}
            out.append((("event", span.start.isoformat(timespec="minutes")), within))
            break
    if row.place is not None:
        out.append((("place", str(row.place)), {"place_ids": [str(row.place)]}))
    if row.camera is not None:
        out.append((("camera", row.camera), {"camera_models": [row.camera]}))
    return out


def build(rows: Sequence[Row], albums: Mapping[str, Sequence[Row]], *, detail: int = 2) -> Graph:
    """``rows``: the scope. ``albums``: the same for the members of each album."""
    hits = [r for r in rows if r.count]
    if not hits:
        return Graph(0, "day")
    total = sum(r.count for r in hits)
    first, last = min(r.first for r in hits), max(r.last for r in hits)
    unit = time_unit(first, last)
    if unit == "day":
        events = sessions(r for r in rows if first.date() <= r.first.date() <= last.date())
    else:
        per_day: Counter[date] = Counter()
        for r in rows:
            per_day[r.first.date()] += r.dated
        events = busy_days(+per_day)

    tally = _Tally()
    for row in hits:
        found = _names(row, unit, events)
        for i, (name, fields) in enumerate(found):
            tally.add(name, fields, row)
            for other, _ in found[i + 1 :]:
                tally.pairs[name, other] += row.count
    for album, members in albums.items():
        name = ("album", album)
        for row in members:
            if row.count:
                tally.add(name, {"album_ids": [album]}, row)
                for other, _ in _names(row, unit, events):
                    tally.pairs[name, other] += row.count

    out = Graph(total, unit)
    left_out: set[Name] = set()
    for name, count in tally.count.items():
        if name[0] != "time" and count >= EVERYWHERE * total:
            out.everywhere.append(tally.node(name))
            left_out.add(name)
    for (a, b), n in tally.pairs.items():
        # A session that is its whole day adds nothing to the day.
        if a[0] == "time" and b[0] == "event" and n == tally.count[a] == tally.count[b]:
            left_out.add(b)
    _prune(out, tally, left_out, *DETAIL[detail])
    return out


def _prune(out: Graph, tally: _Tally, left_out: set[Name], least: int, links: int) -> None:
    """The largest nodes, and of each its strongest links. Every node keeps its strongest one
    however few photos it has, so nothing is lost for being small."""
    ranked = sorted(
        (n for n in tally.count if n not in left_out), key=lambda n: (-tally.count[n], n)
    )
    shown = set(ranked[:MAX_NODES])
    out.nodes = [tally.node(n) for n in ranked[:MAX_NODES]]
    out.more = dict(Counter(n[0] for n in ranked[MAX_NODES:]))
    of: dict[Name, list[Edge]] = defaultdict(list)
    for (a, b), n in tally.pairs.items():
        if a in shown and b in shown:
            strength = min(1.0, n / (tally.count[a] * tally.count[b]) ** 0.5)
            edge = Edge(a, b, n, strength)
            of[a].append(edge)
            of[b].append(edge)
    keep: set[Edge] = set()
    for found in of.values():
        found.sort(key=_strongest)
        keep.update(e for i, e in enumerate(found[:links]) if i == 0 or e.count >= least)
    out.edges = sorted(keep, key=_strongest)[:MAX_EDGES]


def _strongest(edge: Edge) -> tuple[Any, ...]:
    return (-edge.strength, -edge.count, edge.a, edge.b)
