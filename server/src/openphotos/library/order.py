"""The manual order of an album (OP-041; server/README.md, "Album order").

``album_assets.position`` holds the place of an item. The order of an album's items is:

1. ``position`` ascending, items without one last;
2. then when the item was added, so new photos go to the end;
3. then capture time and id (photos added together).

A RAW+JPEG pair is one item: it takes the values of the displayed file's membership, or of the
other file's when the displayed one has none, and a move writes both.

A move is relative ("put these before that one"), worked out from the current order under a lock on
the album row, so two people moving things at the same moment both take effect, one after the
other. Only the moved rows are written, plus, the first time, the rows before the target that have
no position yet.
"""

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal, localcontext

from sqlalchemy import ColumnElement, Select, and_, bindparam, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from openphotos.db.models import Album, AlbumAsset, Asset
from openphotos.library.albums import touch
from openphotos.library.filters import album_members
from openphotos.library.pairs import displayed

ALBUM_SORT = "album"
# Enough digits for any number of moves into the same gap (each adds about a third of a digit).
PRECISION = 10_000

_Own = aliased(AlbumAsset, name="order_own")
_Pair = aliased(AlbumAsset, name="order_pair")


class AnchorGone(LookupError):
    """The photo to move in front of is no longer in the album."""


def _position() -> ColumnElement[Decimal | None]:
    return func.coalesce(_Own.position, _Pair.position)


def in_album_order(query: Select, album_id: uuid.UUID) -> Select:
    """``query`` (over ``Asset``, scoped to the album's members) in the album's order."""
    return (
        query.outerjoin(_Own, and_(_Own.album_id == album_id, _Own.asset_id == Asset.id))
        .outerjoin(_Pair, and_(_Pair.album_id == album_id, _Pair.asset_id == Asset.paired_with))
        .order_by(
            _position().asc().nulls_last(),
            func.coalesce(_Own.added_at, _Pair.added_at).asc(),
            Asset.taken_at_sort.asc(),
            Asset.id.asc(),
        )
    )


def positions_between(low: Decimal | None, high: Decimal | None, count: int) -> list[Decimal]:
    """``count`` ascending positions strictly between ``low`` and ``high`` (None: unbounded),
    with as few decimals as fit. ``low`` must be below ``high``."""
    with localcontext() as ctx:
        ctx.prec = PRECISION
        if low is None:
            if high is None:
                return [Decimal(i) for i in range(1, count + 1)]
            start = high.to_integral_value(rounding=ROUND_FLOOR) - count - 1
            return [start + i for i in range(1, count + 1)]
        if high is None:
            start = low.to_integral_value(rounding=ROUND_CEILING)
            return [start + i for i in range(1, count + 1)]
        scale = 0
        while True:
            first = int(low.scaleb(scale).to_integral_value(rounding=ROUND_FLOOR)) + 1
            last = int(high.scaleb(scale).to_integral_value(rounding=ROUND_CEILING)) - 1
            room = last - first + 1
            if room >= count:
                return [
                    Decimal(first + (i * (room + 1)) // (count + 1) - 1).scaleb(-scale)
                    for i in range(1, count + 1)
                ]
            scale += 1


@dataclass(frozen=True)
class Item:
    """One item of the album: its files (both of a RAW+JPEG pair) and its position."""

    ids: tuple[uuid.UUID, ...]
    position: Decimal | None
    live: bool  # not in the trash; a trashed item keeps its place but cannot be moved


def plan_move(
    items: Sequence[Item], wanted: set[uuid.UUID], before: uuid.UUID | None
) -> tuple[int, dict[uuid.UUID, Decimal]]:
    """What moving ``wanted`` in front of ``before`` (None: to the end) writes: how many items
    move, and the new position per file. ``items`` is the current order. Moved items keep the
    order they had among themselves."""
    moved: list[Item] = []
    rest: list[Item] = []
    for item in items:
        (moved if item.live and wanted.intersection(item.ids) else rest).append(item)
    if before is None:
        at = len(rest)
    else:
        at = next((n for n, i in enumerate(rest) if i.live and before in i.ids), -1)
        if at < 0:
            raise AnchorGone(str(before))
    order = [*rest[:at], *moved, *rest[at:]]
    if not moved or order == list(items):
        return 0, {}

    writes: dict[uuid.UUID, Decimal] = {}

    def place(item: Item, position: Decimal) -> None:
        for ident in item.ids:
            writes.setdefault(ident, position)

    # Everything in front of the target needs a position; the ones without are last among them.
    low: Decimal | None = None
    for item in rest[:at]:
        if item.position is not None:
            low = item.position
        else:
            (low,) = positions_between(low, None, 1)
            place(item, low)
    high = rest[at].position if at < len(rest) else None
    if low is not None and high is not None and high <= low:
        # Two items share a position (a pair that came apart): number the whole album again.
        writes.clear()
        for item, position in zip(order, positions_between(None, None, len(order)), strict=True):
            place(item, position)
        return len(moved), writes
    for item, position in zip(moved, positions_between(low, high, len(moved)), strict=True):
        place(item, position)
    return len(moved), writes


async def _items(db: AsyncSession, album_id: uuid.UUID) -> list[Item]:
    query = select(Asset.id, Asset.paired_with, _position(), Asset.trashed_at).where(
        album_members(album_id), displayed()
    )
    rows = (await db.execute(in_album_order(query, album_id))).tuples()
    return [
        Item((ident,) if pair is None else (ident, pair), position, trashed is None)
        for ident, pair, position, trashed in rows
    ]


async def move(
    db: AsyncSession, album_id: uuid.UUID, asset_ids: Sequence[uuid.UUID], before: uuid.UUID | None
) -> int:
    """Moves the album's items in front of ``before`` (None: to the end) and returns how many
    moved. Ids that are not in the album are skipped. The caller has checked access and commits."""
    # One move at a time per album; adds wait too (their foreign key shares this row).
    await db.execute(select(Album.id).where(Album.id == album_id).with_for_update())
    count, writes = plan_move(await _items(db, album_id), set(asset_ids), before)
    if not writes:
        return 0
    table = AlbumAsset.__table__
    connection = await db.connection()
    await connection.execute(
        update(table)  # type: ignore[arg-type]
        .where(table.c.album_id == album_id, table.c.asset_id == bindparam("member"))
        .values(position=bindparam("place")),
        [{"member": member, "place": place} for member, place in writes.items()],
    )
    # Membership is not in the change log by row: the album is what clients see change.
    await touch(db, album_id)
    return count
