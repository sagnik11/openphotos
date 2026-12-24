"""Average linkage: groups vectors so that the members of a group are alike on average.

Two groups are joined while the mean similarity of all pairs between them is at least the
threshold, the most alike first. The mean, not the best pair: one face that looks like two people
does not join them, as it does when each face only has to be close to some other one.

For vectors of length 1, the mean similarity of all pairs between two groups is the dot product of
their means. So a group is one vector, and nothing here grows with the number of pairs.

Joining the most alike pair again and again gives the same groups as joining, all at once, every
two groups that are each other's most alike: a joined group is never more alike to a third than the
better of its parts was. The same fact says that what is below the threshold now stays below it.
Each group therefore keeps a short list of its nearest ones, and a bound for all that are not on
the list. Only when the best on the list falls below the bound are all groups looked at again.

The memory is that of the vectors, some numbers for each, and one block of similarities; the time
is that of comparing all pairs once, and little after that. The order of the input does not matter.
"""

from collections.abc import Callable
from typing import Any

import numpy as np
from numpy.typing import NDArray

from openphotos.ml.faces_image import Floats

Indices = NDArray[np.intp]

NEAR = 16  # length of the list
BLOCK = 8_000_000  # similarities computed at once: 32 MB
_ROUNDING = 1e-5  # two ways to compute one similarity differ by less


class _Groups:
    """One row for each group; a joined group lives on in the lower row of its two."""

    def __init__(self, vectors: Floats, threshold: float, check: Callable[[], None]) -> None:
        count = len(vectors)
        self.threshold = threshold
        self.check = check
        self.mean = vectors
        self.size = np.ones(count, dtype=np.int64)
        self.parent = np.arange(count)
        self.near = np.full((count, NEAR), -1, dtype=np.int32)  # rows, or -1
        self.bound = np.full(count, -np.inf, dtype=np.float32)
        self.best = np.full(count, -1, dtype=np.intp)
        self.best_value = np.full(count, -np.inf, dtype=np.float32)
        self.open = np.arange(count)  # groups that may still be joined

    def search(self, rows: Indices) -> None:
        """Fills the lists of ``rows`` from all open groups."""
        everyone = self.open
        others = self.mean if len(everyone) == len(self.mean) else self.mean[everyone]
        step = max(1, BLOCK // max(1, len(everyone)))
        for start in range(0, len(rows), step):
            self.check()
            some = rows[start : start + step]
            alike = self.mean[some] @ others.T
            hits = alike >= self.threshold - _ROUNDING
            hits[everyone[None, :] == some[:, None]] = False
            for i in np.flatnonzero(hits.any(axis=1)):
                row = some[i]
                found = np.flatnonzero(hits[i])
                bound = -np.inf
                if len(found) > NEAR:
                    order = np.argpartition(-alike[i, found], NEAR)
                    bound = alike[i, found[order[NEAR]]]
                    found = found[order[:NEAR]]
                self.near[row] = -1
                self.near[row, : len(found)] = everyone[found]
                self.bound[row] = bound
            none = some[~hits.any(axis=1)]
            self.near[none] = -1
            self.bound[none] = -np.inf

    def _alike(self, rows: Indices, lists: NDArray[Any]) -> Floats:
        """The similarity of each row to those on its list; -inf for an empty place, itself, and
        whatever is below the threshold."""
        values = np.empty(lists.shape, dtype=np.float32)
        step = max(1, BLOCK // (lists.shape[1] * self.mean.shape[1] * 4))
        for start in range(0, len(rows), step):
            self.check()
            part = slice(start, start + step)
            values[part] = np.einsum(
                "rd,rkd->rk", self.mean[rows[part]], self.mean[lists[part]], optimize=False
            )
        values[(lists < 0) | (lists == rows[:, None]) | (values < self.threshold)] = -np.inf
        return values

    def choose(self, rows: Indices) -> None:
        """Finds the most alike group of each of ``rows``, the lowest row where two are equal."""
        for again in (False, True):
            lists = self.near[rows]
            values = self._alike(rows, lists)
            lists[values == -np.inf] = -1
            self.near[rows] = lists
            value = values.max(axis=1)
            candidates = np.where(values == value[:, None], lists, len(self.mean))
            self.best[rows] = np.where(value > -np.inf, candidates.min(axis=1), -1)
            self.best_value[rows] = value
            if again:
                return
            rows = rows[value < self.bound[rows] - _ROUNDING]
            if not len(rows):
                return
            self.search(rows)

    def pairs(self) -> tuple[Indices, Indices]:
        """The groups that are each other's most alike, as (lower rows, higher rows)."""
        rows = self.open[self.best[self.open] >= 0]
        if not len(rows):
            return rows, rows
        best = self.best[rows]
        mutual = (self.best[best] == rows) & (rows < best)
        if mutual.any():
            return rows[mutual], best[mutual]
        # Only where similarities are equal but for their rounding. The most alike pair is right.
        top = rows[self.best_value[rows] == self.best_value[rows].max()][0]
        pair = np.sort(np.array([top, self.best[top]]))
        return pair[:1], pair[1:]

    def join(self, low: Indices, high: Indices) -> None:
        a, b = self.size[low], self.size[high]
        share = (a / (a + b)).astype(np.float32)[:, None]
        self.mean[low] = self.mean[low] * share + self.mean[high] * (1 - share)
        self.size[low] = a + b
        self.parent[high] = low
        into = np.arange(len(self.mean) + 1, dtype=np.int32)
        into[-1] = -1  # an empty place stays one
        into[high] = low
        closed = np.zeros(len(self.mean) + 1, dtype=bool)
        closed[low] = closed[high] = True

        both = np.sort(into[np.hstack([self.near[low], self.near[high]])], axis=1)
        both[:, 1:][both[:, 1:] == both[:, :-1]] = -1  # once each
        values = self._alike(low, both)
        order = np.argsort(-values, axis=1, kind="stable")
        both = np.take_along_axis(both, order, axis=1)
        values = np.take_along_axis(values, order, axis=1)
        both[values == -np.inf] = -1
        self.near[low] = both[:, :NEAR]
        self.bound[low] = np.maximum.reduce([self.bound[low], self.bound[high], values[:, NEAR]])

        left = np.ones(len(self.mean), dtype=bool)
        left[high] = False
        rows = np.union1d(self.open[left[self.open]], low)
        touched = rows[closed[self.near[rows]].any(axis=1) | closed[rows]]
        self.near[touched] = into[self.near[touched]]
        self.open = rows
        self.choose(touched)
        self.open = rows[self.best[rows] >= 0]


def average_linkage(
    vectors: Floats, threshold: float, check: Callable[[], None] = lambda: None
) -> list[Indices]:
    """The groups of two or more, as sorted row numbers, the largest group first.

    ``vectors`` have length 1. ``check`` is called often (many times a second); it may wait, to let
    more urgent work go first, or raise, to stop."""
    if threshold <= 0:
        raise ValueError("the threshold must be over 0")
    vectors = np.asarray(vectors, dtype=np.float32)
    if vectors.ndim != 2 or not np.isfinite(vectors).all():
        raise ValueError("vectors must be rows of numbers")
    if len(vectors) < 2:
        return []
    # An order that depends on the vectors alone, so the order they came in changes nothing.
    # This is ``np.lexsort(vectors.T)``, a column at a time: all at once takes seconds.
    order = np.arange(len(vectors))
    for column in vectors.T:
        check()
        order = order[np.argsort(column[order], kind="stable")]
    groups = _Groups(vectors[order], threshold, check)
    groups.search(groups.open)
    groups.choose(groups.open)
    groups.open = groups.open[groups.best[groups.open] >= 0]
    while True:
        check()
        low, high = groups.pairs()
        if not len(low):
            break
        groups.join(low, high)
    root = groups.parent  # the parent is always a lower row
    while not np.array_equal(root, root[root]):
        root = root[root]
    by_root = np.argsort(root, kind="stable")
    starts = np.flatnonzero(np.diff(root[by_root], prepend=-1))
    members = [np.sort(order[part]) for part in np.split(by_root, starts[1:]) if len(part) > 1]
    return sorted(members, key=lambda rows: (-len(rows), int(rows[0])))
