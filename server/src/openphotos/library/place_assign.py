"""Giving assets their place: GPS position in, ``assets.place_id`` out (OP-025).

``assign_places`` is the only writer. The ``place`` stage and its backfill call it
(``openphotos.jobs.places``); so can a request that has just changed a position (OP-047), to answer
with the new place already set: write the position, flush, call it with the ids, commit. If a
writer forgets, nothing goes wrong for long: the trigger ``op_assets_touch`` (migration 0021) clears
the place of an asset whose position changes, and the backfill finds it.

A RAW+JPEG pair gets one place, that of the displayed file (the JPEG), so the two never disagree
when their positions differ by a few metres. A file without a position has no place, whatever its
partner has: it is listed under "No location" and the map does not show it either.
"""

import uuid
from collections.abc import Iterable, Sequence

import anyio
from sqlalchemy import or_, select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from openphotos.db.models import Asset, Place
from openphotos.library.places import PlaceInfo, info_chain
from openphotos.places.gazetteer import PLACE_VERSION, Gazetteer, Node

_WRITE = text(
    """
UPDATE assets SET place_id = v.place, place_version = :version
FROM unnest(CAST(:ids AS uuid[]), CAST(:places AS integer[])) AS v(id, place)
WHERE assets.id = v.id
  AND (assets.place_id, assets.place_version) IS DISTINCT FROM (v.place, :version)
"""
)


async def assign_places(
    db: AsyncSession,
    gazetteer: Gazetteer,
    asset_ids: Sequence[uuid.UUID],
    *,
    skip_locked: bool = False,
) -> int:
    """Sets the place of these assets, and of their RAW+JPEG partners, from their positions.
    Returns how many assets were looked at. ``skip_locked`` leaves out rows another transaction
    holds, and the other file of such a row (for the backfill, which comes back later). Does not
    commit."""
    if not asset_ids:
        return 0
    # Read first, not as a subquery of the next statement: that would scan the whole table.
    partners = await db.scalars(
        select(Asset.paired_with).where(
            Asset.id.in_(list(asset_ids)), Asset.paired_with.is_not(None)
        )
    )
    ids = list({*asset_ids, *(p for p in partners if p is not None)})
    rows = (
        await db.execute(
            select(Asset.id, Asset.paired_with, Asset.is_raw, Asset.gps_lat, Asset.gps_lon)
            .where(or_(Asset.id.in_(ids), Asset.paired_with.in_(ids)))
            .order_by(Asset.id)
            .with_for_update(skip_locked=skip_locked)
        )
    ).all()
    locked = {row[0] for row in rows}
    where: dict[uuid.UUID, tuple[float, float]] = {}
    jpeg_of: dict[uuid.UUID, uuid.UUID] = {}
    for asset_id, partner, is_raw, lat, lon in rows:
        if partner is not None and partner not in locked:
            continue  # someone holds the other file: its position is not known, so both wait
        if lat is not None and lon is not None:
            where[asset_id] = (lat, lon)
            if is_raw and partner is not None:
                jpeg_of[asset_id] = partner
    if not where:
        return 0
    points = {i: where.get(jpeg_of.get(i, i), own) for i, own in where.items()}

    def locate() -> dict[tuple[float, float], Node | None]:
        return {p: gazetteer.locate(*p) for p in set(points.values())}

    found = await anyio.to_thread.run_sync(locate)
    nodes = {n.id: n for n in found.values() if n is not None}
    await _store_places(db, (i for n in nodes.values() for i in info_chain(gazetteer, n)))
    placed = {i: node.id if (node := found[p]) else None for i, p in points.items()}
    await db.execute(
        _WRITE,
        {"ids": list(placed), "places": list(placed.values()), "version": PLACE_VERSION},
    )
    return len(placed)


async def _store_places(db: AsyncSession, infos: Iterable[PlaceInfo]) -> None:
    """Makes sure ``places`` has these rows as the gazetteer has them now. Rows that are already
    right are only read: writing them would make every upload wait for the row of its country."""
    wanted = {i.id: i for i in infos}
    if not wanted:
        return
    current = {
        p.id: PlaceInfo.of(p)
        for p in await db.scalars(
            select(Place)
            .where(Place.id.in_(list(wanted)))
            .execution_options(populate_existing=True)
        )
    }
    missing = [wanted[i] for i in sorted(wanted) if current.get(i) != wanted[i]]
    if not missing:
        return
    insert = pg_insert(Place).values([i.columns() for i in missing])
    changed = {c: insert.excluded[c] for c in missing[0].columns() if c != "id"}
    await db.execute(insert.on_conflict_do_update(index_elements=["id"], set_=changed))
