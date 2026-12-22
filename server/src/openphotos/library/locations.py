"""Setting where a photo was taken (OP-047; 07-map-and-places.md section 6).

A position is ``assets.gps_lat``, ``gps_lon`` and ``gps_alt`` with ``gps_source``: ``exif`` (read
from the file) or ``user``. ``edit_locked`` runs one mode over locked assets:

* ``set``: the position the user chose.
* ``remove``: no position. If the file has one, ``gps_source`` is ``user`` and the metadata stage
  does not bring it back.
* ``reset``: what the file says (``asset_metadata.gps_original``), which may be nothing.
* ``withhold`` (an import, OP-064): no position whatever the file says, which may not be read yet.

The first edit of a photo keeps the file's position in ``gps_original``; the metadata stage never
overwrites a ``user`` position and only refreshes that copy. The file is never touched.

Nothing here assigns a position on its own. ``near_in_time`` and ``by_day`` only answer what the
user could choose: positions of photos of the same library, taken around the same time.
"""

import uuid
from bisect import bisect_left
from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from typing import Any, Literal

from sqlalchemy import select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from openphotos.db.models import Asset, AssetMetadata
from openphotos.places.gazetteer import distance_km

NEAR = timedelta(hours=2)  # "Same as...": photos taken at most this far apart
MAX_SUGGESTIONS = 3
SAME_DAY_KM = 50  # a day is suggested as one place when all its photos are this close together
# Dates that do not say when a picture was taken: a photo is not "taken around the same time" as
# whatever was uploaded together.
WEAK_DATES = ("upload-time", "file-mtime")
_NEIGHBOURS = 50  # looked at on each side of a photo
_MAX_CANDIDATES = 50_000


# --- Editing ----------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Position:
    lat: float
    lon: float
    alt: float | None = None

    def snapshot(self) -> dict[str, float | None]:
        return {"lat": self.lat, "lon": self.lon, "alt": self.alt}

    @classmethod
    def of(cls, value: Any) -> "Position | None":
        """From ``gps_original``."""
        if not isinstance(value, dict) or value.get("lat") is None or value.get("lon") is None:
            return None
        return cls(value["lat"], value["lon"], value.get("alt"))


@dataclass(frozen=True, slots=True)
class LocationEdit:
    mode: Literal["set", "remove", "reset", "withhold"]
    position: Position | None = None  # for ``set``


def position_of(asset: Asset) -> Position | None:
    if asset.gps_lat is None or asset.gps_lon is None:
        return None
    return Position(asset.gps_lat, asset.gps_lon, asset.gps_alt)


def edit_asset(asset: Asset, original: Position | None, edit: LocationEdit) -> bool:
    """Applies the edit to the loaded row; ``original`` is what the file says. Returns whether
    anything changed."""
    current = position_of(asset)
    target: Position | None
    source: str | None
    if edit.mode == "reset":
        if asset.gps_source != "user":
            return False
        target, source = original, "exif" if original is not None else None
    elif edit.mode == "remove":
        if current is None:
            return False
        # "user" keeps the file's position out. Without one there is nothing to keep out, and the
        # photo is again one that never had a location (this is also how "Undo" works).
        in_file = original is not None or asset.gps_source != "user"
        target, source = None, "user" if in_file else None
    elif edit.mode == "withhold":
        target, source = None, "user"
    else:
        target, source = edit.position, "user"
    if (target, source) == (current, asset.gps_source):
        return False
    before = (asset.gps_lat, asset.gps_lon)
    asset.gps_lat = target.lat if target else None
    asset.gps_lon = target.lon if target else None
    asset.gps_alt = target.alt if target else None
    asset.gps_source = source
    if (asset.gps_lat, asset.gps_lon) == before:
        asset.rev += 1  # the trigger (0013) counts a new position, not who it is from
    return True


async def originals(
    db: AsyncSession, asset_ids: Iterable[uuid.UUID]
) -> dict[uuid.UUID, Position | None]:
    """What the files of these assets say, for those the metadata stage has read."""
    rows = await db.execute(
        select(AssetMetadata.asset_id, AssetMetadata.gps_original).where(
            AssetMetadata.asset_id.in_(list(asset_ids))
        )
    )
    return {i: Position.of(value) for i, value in rows.tuples()}


async def withdrawn(db: AsyncSession, asset_ids: Iterable[uuid.UUID]) -> set[uuid.UUID]:
    """Those whose file says a position the user removed or replaced, so nobody else may get it as
    it is (``sharing.cleaning``). An edited photo whose file was not read yet counts too: nobody
    knows what it says."""
    rows = await db.execute(
        select(
            Asset.id,
            Asset.gps_lat,
            Asset.gps_lon,
            AssetMetadata.gps_original,
            AssetMetadata.parser_version,
        )
        .outerjoin(AssetMetadata, AssetMetadata.asset_id == Asset.id)
        .where(Asset.id.in_(list(asset_ids)), Asset.gps_source == "user")
    )
    out: set[uuid.UUID] = set()
    for i, lat, lon, value, read_by in rows.tuples():
        original = Position.of(value)
        if original is None:
            if not read_by:
                out.add(i)
        elif (original.lat, original.lon) != (lat, lon):
            out.add(i)
    return out


async def edit_locked(
    db: AsyncSession, assets: dict[uuid.UUID, Asset], edit: LocationEdit
) -> list[uuid.UUID]:
    """Runs ``edit`` over locked assets (``dates.lock_assets``) and flushes. Returns those that
    changed. Does not commit; the caller gives them their places (``assign_places``)."""
    return await edit_each(db, assets, dict.fromkeys(assets, edit))


async def edit_each(
    db: AsyncSession, assets: dict[uuid.UUID, Asset], edits: dict[uuid.UUID, LocationEdit]
) -> list[uuid.UUID]:
    """``edit_locked`` with an edit of its own for each asset; those without one stay."""
    stored = await originals(db, edits)
    keep: list[dict[str, Any]] = []
    changed: list[uuid.UUID] = []
    for asset in assets.values():
        current, source = position_of(asset), asset.gps_source
        edit = edits.get(asset.id)
        if edit is None or not edit_asset(asset, stored.get(asset.id), edit):
            continue
        changed.append(asset.id)
        if source != "user" and current is not None and stored.get(asset.id) != current:
            keep.append(
                {
                    "asset_id": asset.id,
                    "library_id": asset.library_id,
                    # For a row that does not exist yet: the metadata stage replaces both.
                    "raw": {},
                    "parser_version": "",
                    "gps_original": current.snapshot(),
                }
            )
    if keep:
        insert = pg_insert(AssetMetadata).values(keep)
        await db.execute(
            insert.on_conflict_do_update(
                index_elements=["asset_id"], set_={"gps_original": insert.excluded.gps_original}
            )
        )
    await db.flush()
    return changed


# --- Suggesting -------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Located:
    """A photo with a position."""

    id: uuid.UUID
    taken: datetime  # wall clock
    lat: float
    lon: float
    place_id: int | None

    @property
    def spot(self) -> tuple[float, ...]:
        """Photos of one spot make one suggestion: those of a place, or about a kilometre."""
        if self.place_id is not None:
            return (self.place_id,)
        return (round(self.lat, 2), round(self.lon, 2))


@dataclass(frozen=True, slots=True)
class Suggestion:
    photo: Located
    gap: timedelta  # when it was taken, after (or, negative, before) the photo to place


_CANDIDATES = text(
    """
SELECT a.id, a.taken_at_sort, a.gps_lat, a.gps_lon, a.place_id
FROM unnest(CAST(:starts AS timestamp[]), CAST(:ends AS timestamp[])) AS w(lo, hi)
JOIN assets a ON a.library_id = :library AND a.trashed_at IS NULL
    AND a.taken_at_sort >= w.lo AND a.taken_at_sort < w.hi
WHERE a.gps_lat IS NOT NULL AND a.gps_lon IS NOT NULL AND a.taken_at_local IS NOT NULL
    AND a.taken_at_source <> ALL(CAST(:weak AS text[]))
ORDER BY a.taken_at_sort, a.id
LIMIT :limit
"""
)


def merged(windows: Iterable[tuple[datetime, datetime]]) -> list[tuple[datetime, datetime]]:
    """The same time without overlaps, so no photo is read twice."""
    out: list[tuple[datetime, datetime]] = []
    for start, end in sorted(windows):
        if out and start <= out[-1][1]:
            out[-1] = (out[-1][0], max(out[-1][1], end))
        else:
            out.append((start, end))
    return out


async def _located(
    db: AsyncSession, library_id: uuid.UUID, windows: Iterable[tuple[datetime, datetime]]
) -> list[Located]:
    """The library's own photos with a position and a real capture date in these windows."""
    spans = merged(windows)
    if not spans:
        return []
    rows = await db.execute(
        _CANDIDATES,
        {
            "library": library_id,
            "starts": [s for s, _ in spans],
            "ends": [e for _, e in spans],
            "weak": list(WEAK_DATES),
            "limit": _MAX_CANDIDATES,
        },
    )
    return [Located(*row) for row in rows]


@dataclass(frozen=True, slots=True)
class Target:
    """A photo to find a position for."""

    id: uuid.UUID
    partner: uuid.UUID | None
    taken: datetime


def nearest(targets: Sequence[Target], candidates: Sequence[Located]) -> list[Suggestion]:
    """The spots photographed closest in time to any of the targets, closest first.
    ``candidates`` are in the order they were taken."""
    times = [c.taken for c in candidates]
    best: dict[tuple[float, ...], Suggestion] = {}
    for target in targets:
        at = bisect_left(times, target.taken)
        for c in candidates[max(0, at - _NEIGHBOURS) : at + _NEIGHBOURS]:
            gap = c.taken - target.taken
            if abs(gap) > NEAR or c.id in (target.id, target.partner):
                continue
            known = best.get(c.spot)
            if known is None or abs(gap) < abs(known.gap):
                best[c.spot] = Suggestion(c, gap)
    return sorted(best.values(), key=lambda s: (abs(s.gap), s.photo.id))[:MAX_SUGGESTIONS]


async def near_in_time(
    db: AsyncSession, library_id: uuid.UUID, asset_ids: Sequence[uuid.UUID]
) -> list[Suggestion]:
    """For "Same as...": where the library's own photos within two hours of these were taken. Ids
    that are not the library's are ignored."""
    rows = await db.execute(
        select(Asset.id, Asset.paired_with, Asset.taken_at_local).where(
            Asset.library_id == library_id,
            Asset.id.in_(list(asset_ids)),
            Asset.trashed_at.is_(None),
            Asset.taken_at_local.is_not(None),
            Asset.taken_at_source.not_in(WEAK_DATES),
        )
    )
    targets = [Target(i, partner, taken) for i, partner, taken in rows.tuples() if taken]
    end = NEAR + timedelta(microseconds=1)  # a window leaves out its end
    windows = [(t.taken - NEAR, t.taken + end) for t in targets]
    return nearest(targets, await _located(db, library_id, windows))


@dataclass(frozen=True, slots=True)
class DaySuggestion:
    day: date
    photo: Located
    count: int  # photos of that day that have a position


def one_place(photos: Sequence[Located]) -> Located | None:
    """The photo whose position stands for all of these: one in the middle of the most
    photographed spot. None when they are too far apart to be one place."""
    if not photos:
        return None
    spot, _ = Counter(p.spot for p in photos).most_common(1)[0]
    there = [p for p in photos if p.spot == spot]
    sample = there[:: len(there) // 50 + 1]

    def apart(p: Located) -> float:
        return sum(distance_km(p.lat, p.lon, o.lat, o.lon) for o in sample)

    middle = min(sample, key=lambda p: (apart(p), p.id))
    if any(distance_km(middle.lat, middle.lon, p.lat, p.lon) > SAME_DAY_KM for p in photos):
        return None
    return middle


async def by_day(
    db: AsyncSession, library_id: uuid.UUID, days: Iterable[date]
) -> list[DaySuggestion]:
    """For each day on which the library's photos with a position were all taken around one place,
    that place. Days without one are left out."""
    starts = [datetime.combine(d, time.min) for d in set(days)]
    windows = [(s, s + timedelta(days=1)) for s in starts]
    found: dict[date, list[Located]] = {}
    for photo in await _located(db, library_id, windows):
        found.setdefault(photo.taken.date(), []).append(photo)
    out: list[DaySuggestion] = []
    for day, photos in sorted(found.items(), reverse=True):
        middle = one_place(photos)
        if middle is not None:
            out.append(DaySuggestion(day, middle, len(photos)))
    return out
