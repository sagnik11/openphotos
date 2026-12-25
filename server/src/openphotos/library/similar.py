"""Photos that look alike, for review (OP-066). Nothing here removes anything by itself.

Each photo has a 64-bit dHash of its thumbnail (``assets.phash``). Two photos look alike when few
of its bits differ, and how few depends on what else is known:

* **the same scene, shot again**: at most ``NEAR`` bits, and taken within ``WINDOW_S`` of the last
  photo of the group. Both need a real capture time.
* **the same picture, saved again** (a smaller copy, a messenger's version): at most ``COPY``
  bits, whenever it was taken. A picture with almost no structure (a dark frame, a white page) says
  too little for this and is only compared with its neighbours in time.

A group is built around its first photo: every member is within ``NEAR`` bits of it. So a long
series that slowly changes becomes several groups, not one whose ends have nothing in common.

The hashes of a library are read in one statement and compared here, not in the database: that
takes no extension and one round trip. ``COPY`` = 3 differences in four 16-bit pieces leave at
least one piece equal, so only photos that share a piece are compared. ``RECENT`` and ``CROWDED``
bound the work for every library.

``ml.shots`` puts these groups together into series of shots of one scene, when smart search is on.
"""

import uuid
from collections import deque
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from typing import NamedTuple

from sqlalchemy import BigInteger, and_, delete, extract, func, or_, select, update
from sqlalchemy import cast as sql_cast
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from openphotos.db.models import Asset, SimilarReview
from openphotos.ids import uuid7
from openphotos.library import albums as album_service
from openphotos.library.filters import no_jit
from openphotos.library.pairs import displayed, with_partners
from openphotos.media.pairing import CAPTURE_SOURCES

NEAR = 10
COPY = 3
WINDOW_S = 120
MIN_STRUCTURE = 8  # of the 64 bits, how many must differ from an all-equal hash
MAX_GROUP = 200  # photos; the next one starts another group
RECENT = 64  # groups a photo is compared with as its neighbours in time
CROWDED = 64  # hashes with an equal piece that are compared, the latest first

_BITS = (1 << 64) - 1
_TIMED_SOURCES = (*CAPTURE_SOURCES, "user")


class Hashed(NamedTuple):
    id: uuid.UUID
    phash: int  # as stored (signed), or not
    taken_s: int | None  # capture wall clock in seconds; None when it is not a real capture time
    review: uuid.UUID | None  # the review that kept it, with the others that have the same


@dataclass(slots=True)
class Group:
    anchor: int
    last_s: int | None
    ids: list[uuid.UUID] = field(default_factory=list)
    reviews: set[uuid.UUID | None] = field(default_factory=set)


def is_reviewed(reviews: set[uuid.UUID | None]) -> bool:
    """The user kept exactly these together. A photo that came later has no such mark."""
    return len(reviews) == 1 and None not in reviews


class Grouper:
    """Takes photos in timeline order, oldest first, and puts each into the closest group, or a
    new one."""

    def __init__(self) -> None:
        self.groups: list[Group] = []
        self._recent: deque[Group] = deque(maxlen=RECENT)
        # Of pictures with structure: the group of each distinct hash, and the hashes by piece.
        self._by_hash: dict[int, Group] = {}
        self._by_piece: dict[int, list[int]] = {}

    def add(self, photo: Hashed) -> None:
        phash = photo.phash & _BITS
        structured = MIN_STRUCTURE <= phash.bit_count() <= 64 - MIN_STRUCTURE
        group = self._copies(phash) if structured else None
        if group is None and photo.taken_s is not None:
            group = self._neighbours(phash, photo.taken_s)
        if group is None:
            group = Group(phash, photo.taken_s)
            self.groups.append(group)
        group.ids.append(photo.id)
        group.reviews.add(photo.review)
        if photo.taken_s is not None:
            self._touch(group, photo.taken_s)
        if structured:
            if phash not in self._by_hash:
                for piece in _pieces(phash):
                    self._by_piece.setdefault(piece, []).append(phash)
            self._by_hash[phash] = group

    def _touch(self, group: Group, taken_s: int) -> None:
        """Keeps ``_recent`` in the order of the groups' last photos."""
        group.last_s = taken_s
        if self._recent and self._recent[-1] is group:
            return
        for at, other in enumerate(self._recent):
            if other is group:
                del self._recent[at]
                break
        self._recent.append(group)

    def _neighbours(self, phash: int, taken_s: int) -> Group | None:
        best, closest = None, NEAR + 1
        for group in reversed(self._recent):
            if group.last_s is None or taken_s - group.last_s > WINDOW_S:
                break  # the others ended even earlier
            distance = (group.anchor ^ phash).bit_count()
            if distance < closest and len(group.ids) < MAX_GROUP:
                best, closest = group, distance
        return best

    def _copies(self, phash: int) -> Group | None:
        same = self._by_hash.get(phash)
        if same is not None and len(same.ids) < MAX_GROUP:
            return same
        best, closest = None, COPY + 1
        for piece in _pieces(phash):
            for other in reversed(self._by_piece.get(piece, ())[-CROWDED:]):
                distance = (other ^ phash).bit_count()
                if distance >= closest:
                    continue
                group = self._by_hash[other]
                if len(group.ids) < MAX_GROUP and (group.anchor ^ phash).bit_count() <= NEAR:
                    best, closest = group, distance
        return best


def _pieces(phash: int) -> tuple[int, int, int, int]:
    """The four 16-bit pieces, each marked with its place."""
    return (
        phash & 0xFFFF,
        (phash >> 16 & 0xFFFF) | 1 << 16,
        (phash >> 32 & 0xFFFF) | 2 << 16,
        (phash >> 48) | 3 << 16,
    )


def group_all(photos: Iterable[Hashed]) -> list[Group]:
    """Every photo in its group, also alone; each group in the order of ``photos``, which is the
    timeline's, oldest first."""
    grouper = Grouper()
    for photo in photos:
        grouper.add(photo)
    return grouper.groups


def group_similar(photos: Iterable[Hashed]) -> list[list[uuid.UUID]]:
    """The groups of two or more that wait for a review, the latest first."""
    groups = reversed(group_all(photos))
    return [g.ids for g in groups if len(g.ids) > 1 and not is_reviewed(g.reviews)]


# --- Database ---------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Hashes:
    photos: list[Hashed]
    waiting: int  # not processed yet, so not compared


async def read_hashes(db: AsyncSession, library_id: uuid.UUID) -> Hashes:
    """Every photo of the library that the timeline shows: not the trash, and a RAW+JPEG pair as
    its JPEG. A photo is left out until its metadata has been read, since that is what links a
    pair: before it, the two files would look like duplicates."""
    timed = Asset.taken_at_source.in_(_TIMED_SOURCES)
    ready = and_(Asset.phash.is_not(None), Asset.taken_at_source.is_not(None))
    pending = or_(
        and_(Asset.phash.is_(None), Asset.preview_status.is_(None)),
        and_(Asset.phash.is_not(None), Asset.taken_at_source.is_(None)),
    )
    seconds = sql_cast(func.floor(extract("epoch", Asset.taken_at_sort)), BigInteger)
    await no_jit(db)
    rows = await db.execute(
        select(Asset.id, Asset.phash, seconds, timed, ready, SimilarReview.review_id)
        .outerjoin(SimilarReview, SimilarReview.asset_id == Asset.id)
        .where(
            Asset.library_id == library_id,
            Asset.kind == "photo",
            Asset.trashed_at.is_(None),
            Asset.purge_requested_at.is_(None),
            displayed(),
            or_(ready, pending),
        )
        .order_by(Asset.taken_at_sort, Asset.id)
    )
    photos: list[Hashed] = []
    waiting = 0
    for asset_id, phash, taken_s, is_timed, is_ready, review in rows:
        if is_ready and phash is not None:
            photos.append(Hashed(asset_id, phash, taken_s if is_timed else None, review))
        else:
            waiting += 1
    return Hashes(photos, waiting)


class KeepGone(Exception):
    """A photo that was to be kept is not in the library any more."""


class KeepAndTrash(Exception):
    """The same photo, or the two files of one pair, are on both lists."""


async def resolve(
    db: AsyncSession, library_id: uuid.UUID, keep: Sequence[uuid.UUID], trash: Sequence[uuid.UUID]
) -> int:
    """Moves ``trash`` to the trash, with the other file of each pair, and remembers that ``keep``
    were kept together. Returns how many files moved. Does not commit.

    The rows are locked first and every photo to keep must still be there. Without that, two tabs
    that each keep a different photo of a group would trash all of it."""
    keep = list(dict.fromkeys(keep))
    leaving = await with_partners(db, library_id, trash)
    if set(leaving) & set(keep):
        raise KeepAndTrash
    live = set(
        await db.scalars(
            select(Asset.id)
            .where(
                Asset.library_id == library_id,
                Asset.id.in_([*keep, *leaving]),
                Asset.trashed_at.is_(None),
                Asset.purge_requested_at.is_(None),
            )
            .order_by(Asset.id)
            .with_for_update()
        )
    )
    if not live.issuperset(keep):
        raise KeepGone
    moved = [i for i in leaving if i in live]
    if moved:
        await db.execute(update(Asset).where(Asset.id.in_(moved)).values(trashed_at=func.now()))
        await album_service.touch_albums_of(db, library_id, moved)
    if len(keep) > 1:
        review = uuid7()
        marks = insert(SimilarReview).values(
            [{"asset_id": i, "library_id": library_id, "review_id": review} for i in keep]
        )
        await db.execute(
            marks.on_conflict_do_update(
                index_elements=[SimilarReview.asset_id],
                set_={"review_id": marks.excluded.review_id, "reviewed_at": func.now()},
            )
        )
    else:
        await db.execute(delete(SimilarReview).where(SimilarReview.asset_id.in_(keep)))
    return len(moved)
