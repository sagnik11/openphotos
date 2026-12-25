"""Similar shots: photos of one scene, taken soon after each other (OP-066).

``library.similar`` finds nearly identical photos by their hashes. Someone who takes twelve pictures
of a scene moves, zooms and waits in between, and the hashes no longer agree. The vectors of smart
search do. But they say what a picture shows, not when: two sunsets are as alike as two shots of one
sunset. So photos are compared only with series that had a photo within ``window`` seconds before.

What the hashes have put together stays together and goes into a series as one: a photo is in one
group only, and a copy that was saved a year later comes along. A series of one such group is no
series; it stays what it was, "nearly identical".

The vectors come from ``ml.index``, opened, in the api's memory. The comparison runs in a thread. It
takes each photo once, with at most ``RECENT`` series, and turns ``AT_ONCE`` vectors into float32 at
a time, so the work grows with the library and the memory for vectors does not.
"""

import uuid
from collections import deque
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from sqlalchemy import Text, cast, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from openphotos.db.models import AssetVector, Library, Setting
from openphotos.library.similar import MAX_GROUP, Group, Hashed, group_all, is_reviewed
from openphotos.ml.features import SEARCH
from openphotos.ml.index import Block, Stamp

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping

    import numpy as np
    from numpy.typing import NDArray
    from sqlalchemy import ColumnElement

RECENT = 32  # series a photo is compared with
AT_ONCE = 4096


@dataclass(frozen=True, slots=True)
class Found:
    near: list[list[uuid.UUID]]  # nearly identical
    shots: list[list[uuid.UUID]]
    unseen: int  # photos without a vector


@dataclass(slots=True, eq=False)
class Series:
    last_s: int
    place: int  # of its mean, among those of the recent ones; -1 when it is none of them any more
    groups: list[Group] = field(default_factory=list[Group])
    size: int = 0


def search_switch() -> "ColumnElement[Any]":
    """What the owner has said about smart search: ``False`` is off."""
    return select(Setting.value).where(Setting.key == SEARCH.setting).scalar_subquery()


def stamp_columns(library_id: uuid.UUID) -> "tuple[ColumnElement[Any], ...]":
    """What ``stamp_of`` wants, in a statement about the library's own row."""
    mine = AssetVector.library_id == library_id
    seqs = cast(func.coalesce(func.sum(AssetVector.seq), 0), Text)
    return (
        search_switch(),
        select(func.count()).select_from(AssetVector).where(mine).scalar_subquery(),
        select(seqs).where(mine).scalar_subquery(),
        Library.key_version.expression,
    )


def stamp_of(switch: Any, rows: int, seqs: str, key_version: int) -> Stamp | None:
    """What the library's vectors look like, for ``VectorIndex.refresh``. None: the owner has
    switched smart search off."""
    return None if switch is False else Stamp(rows, int(seqs), key_version)


async def read_stamp(db: AsyncSession, library_id: uuid.UUID) -> Stamp | None:
    found = select(*stamp_columns(library_id)).where(Library.id == library_id)
    return stamp_of(*(await db.execute(found)).one())


def group_shots(
    photos: Sequence[Hashed], blocks: Sequence[Block], limits: "Mapping[str, float]"
) -> Found:
    """``photos`` in timeline order, oldest first. The latest group comes first, and in a group the
    oldest photo. ``limits``: ``same``, how alike a photo is to the mean of a series at least, and
    ``window``."""
    import numpy as np

    same, window = limits["same"], limits["window"]
    groups = group_all(photos)
    group_of = {i: at for at, group in enumerate(groups) for i in group.ids}
    series_of: dict[int, Series] = {}
    all_series: list[Series] = []
    recent: deque[Series] = deque()  # in the order of their last photos
    dim = blocks[0].matrix.shape[1] if blocks else 0
    totals = np.zeros((RECENT, dim), np.float32)  # the sum of a series' vectors
    means = np.zeros((RECENT, dim), np.float32)  # the same, of length 1
    seen = 0
    for photo, vector in _with_vectors(photos, blocks):
        seen += 1
        if photo.taken_s is None:
            continue
        at = group_of[photo.id]
        group, mine = groups[at], series_of.get(at)
        if mine is None:
            while recent and photo.taken_s - recent[0].last_s > window:
                recent.popleft().place = -1
            closest = same
            alike = (means @ vector).tolist() if recent else []
            for series in recent:
                if alike[series.place] >= closest and series.size + len(group.ids) <= MAX_GROUP:
                    mine, closest = series, alike[series.place]
            if mine is None:
                if len(recent) == RECENT:
                    recent.popleft().place = -1
                free = set(range(RECENT)) - {series.place for series in recent}
                mine = Series(photo.taken_s, free.pop())
                totals[mine.place] = 0
                all_series.append(mine)
                recent.append(mine)
            mine.groups.append(group)
            mine.size += len(group.ids)
            series_of[at] = mine
        if mine.place < 0 or photo.taken_s - mine.last_s > window:
            continue  # a copy with another date: the series does not go on from there
        total = totals[mine.place]
        total += vector
        means[mine.place] = total / max(float(total @ total) ** 0.5, 1e-9)
        mine.last_s = photo.taken_s
        if recent[-1] is not mine:
            recent.remove(mine)
            recent.append(mine)

    order = {photo.id: n for n, photo in enumerate(photos)}
    shots: list[list[uuid.UUID]] = []
    taken: set[int] = set()
    for series in reversed(all_series):
        if len(series.groups) < 2:
            continue
        taken.update(id(group) for group in series.groups)
        if not is_reviewed({r for group in series.groups for r in group.reviews}):
            ids = [i for group in series.groups for i in group.ids]
            shots.append(sorted(ids, key=order.__getitem__))
    near = [
        g.ids
        for g in reversed(groups)
        if len(g.ids) > 1 and id(g) not in taken and not is_reviewed(g.reviews)
    ]
    return Found(near=near, shots=shots, unseen=len(photos) - seen)


def _with_vectors(
    photos: Sequence[Hashed], blocks: Sequence[Block]
) -> "Iterator[tuple[Hashed, NDArray[np.float32]]]":
    """The photos that have a vector, in the same order, each with it."""
    import numpy as np

    where = {i: (b, row) for b, block in enumerate(blocks) for row, i in enumerate(block.ids)}
    there = [(photo, *where[photo.id]) for photo in photos if photo.id in where]
    for start in range(0, len(there), AT_ONCE):
        some = there[start : start + AT_ONCE]
        matrix = np.empty((len(some), blocks[0].matrix.shape[1]), np.float32)
        of_block = np.array([b for _, b, _ in some], np.intp)
        rows = np.array([row for _, _, row in some], np.intp)
        for b in np.unique(of_block).tolist():
            here = np.flatnonzero(of_block == b)
            matrix[here] = blocks[b].matrix[rows[here]]
        for (photo, _, _), vector in zip(some, matrix, strict=True):
            yield photo, vector
