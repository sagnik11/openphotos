"""Correcting capture dates (OP-042): the arithmetic, and applying it to rows.

A capture date is ``taken_at_local`` (the wall clock, never converted), ``tz_offset_min`` (the
zone's offset when known) and ``taken_at_utc`` (the instant, when known). The pure functions
here compute the new triple for each edit mode; ``apply_edit`` runs one mode over assets in a
transaction.

Modes:

* ``set``: an absolute wall clock. The offset is the one given (``tzOffsetMin``, or the IANA
  ``timeZone``'s offset at that wall clock); when neither is given the asset keeps its own.
* ``shift``: the wall clock moves by a signed duration (a camera clock that was an hour off).
  It is wall-clock arithmetic, so a shift across a daylight-saving change keeps the camera's
  reading: 01:30 plus 1 hour is 02:30 on the wall, whatever the zone did that night. The zone
  offset stays.
* ``zone``: only the zone changes. ``keep: "wall"`` keeps the wall clock (the camera was set to
  the wrong zone label); ``keep: "instant"`` keeps the moment and moves the wall clock to the
  new zone. An IANA zone is resolved per photo, so one choice is right on both sides of a
  daylight-saving change. A wall clock that does not exist (the spring-forward gap) uses the
  offset before the change; an ambiguous one (the fall-back hour) uses the first occurrence.
* ``revert``: back to the value the metadata stage extracted (``taken_at_original``).

The first edit of an asset keeps its extracted date in ``taken_at_original``; ``taken_at_source``
becomes ``user`` and the metadata stage never overwrites a ``user`` date (it only refreshes the
kept original). The file in the bucket is never touched.
"""

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta, tzinfo
from typing import Any, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from openphotos.db.models import Asset

MIN_LOCAL = datetime(1900, 1, 1)
MAX_LOCAL = datetime(2100, 1, 1)  # exclusive
MIN_OFFSET_MIN = -12 * 60
MAX_OFFSET_MIN = 14 * 60

Keep = Literal["wall", "instant"]


class DateEditError(Exception):
    """One asset cannot take the edit; ``reason`` is a stable code for the client."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True, slots=True)
class Stamp:
    local: datetime  # naive wall clock
    offset_min: int | None
    utc: datetime | None  # aware

    def snapshot(self, source: str | None, confidence: str | None) -> dict[str, Any]:
        return {
            "local": self.local.isoformat(),
            "tzOffsetMin": self.offset_min,
            "utc": self.utc.isoformat() if self.utc else None,
            "source": source,
            "confidence": confidence,
        }


@dataclass(frozen=True, slots=True)
class Zone:
    """The zone an edit asks for: a fixed offset, or an IANA zone resolved per photo."""

    offset_min: int | None = None
    name: str | None = None


def load_zone(name: str) -> ZoneInfo:
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError, OSError):
        raise ValueError(f"unknown time zone {name!r}") from None


def check_offset(minutes: int) -> int:
    if not MIN_OFFSET_MIN <= minutes <= MAX_OFFSET_MIN:
        raise ValueError("the offset must be between UTC-12:00 and UTC+14:00")
    return minutes


def _minutes(delta: timedelta | None) -> int:
    if delta is None:  # a zone always has an offset; tzinfo's type allows None
        raise ValueError("the zone has no offset")
    return int(delta.total_seconds() // 60)


def offset_at_wall(zone: tzinfo, local: datetime) -> int:
    """The zone's offset (minutes) at a wall clock; gap and overlap as in the module doc."""
    return _minutes(local.replace(tzinfo=zone, fold=0).utcoffset())


def offset_at_instant(zone: tzinfo, utc: datetime) -> int:
    return _minutes(utc.astimezone(zone).utcoffset())


def _stamp(local: datetime, offset_min: int | None) -> Stamp:
    utc = None
    if offset_min is not None:
        utc = (local - timedelta(minutes=offset_min)).replace(tzinfo=UTC)
    return Stamp(local, offset_min, utc)


def _checked(stamp: Stamp) -> Stamp:
    if not MIN_LOCAL <= stamp.local < MAX_LOCAL:
        raise DateEditError("out_of_range")
    return stamp


def current_stamp(asset: Asset) -> Stamp | None:
    if asset.taken_at_local is None:
        return None
    return Stamp(asset.taken_at_local, asset.tz_offset_min, asset.taken_at_utc)


def apply_set(
    current: Stamp | None, local: datetime, zone: Zone | None, *, keep_offset: bool = True
) -> Stamp:
    """``zone`` None: keep the asset's own offset (``keep_offset``) or make it unknown."""
    if zone is not None and zone.name is not None:
        offset: int | None = offset_at_wall(load_zone(zone.name), local)
    elif zone is not None:
        offset = zone.offset_min
    elif keep_offset and current is not None:
        offset = current.offset_min
    else:
        offset = None
    return _checked(_stamp(local, offset))


def apply_shift(current: Stamp | None, delta: timedelta) -> Stamp:
    if current is None:
        raise DateEditError("no_date")
    local = current.local + delta
    if current.offset_min is not None:
        return _checked(_stamp(local, current.offset_min))
    # Zone unknown. An instant known without a zone (container time, GPS) moves with the clock.
    utc = current.utc + delta if current.utc is not None else None
    return _checked(Stamp(local, None, utc))


def apply_zone(current: Stamp | None, zone: Zone, keep: Keep) -> Stamp:
    if current is None:
        raise DateEditError("no_date")
    if keep == "wall":
        return apply_set(current, current.local, zone)
    instant = current.utc
    if instant is None and current.offset_min is not None:
        instant = (current.local - timedelta(minutes=current.offset_min)).replace(tzinfo=UTC)
    if instant is None:
        raise DateEditError("unknown_instant")
    if zone.name is not None:
        offset = offset_at_instant(load_zone(zone.name), instant)
    elif zone.offset_min is not None:
        offset = zone.offset_min
    else:
        raise DateEditError("unknown_instant")  # a zone-less target cannot keep the moment
    local = instant.replace(tzinfo=None) + timedelta(minutes=offset)
    return _checked(Stamp(local, offset, instant))


def stamp_of_original(original: dict[str, Any]) -> tuple[Stamp, str | None, str | None]:
    utc = original.get("utc")
    return (
        Stamp(
            datetime.fromisoformat(original["local"]),
            original.get("tzOffsetMin"),
            datetime.fromisoformat(utc) if utc else None,
        ),
        original.get("source"),
        original.get("confidence"),
    )


# --- Applying an edit to assets ----------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Edit:
    """One edit mode with its parameters. ``compute`` returns the new stamp for one asset."""

    mode: Literal["set", "shift", "zone", "revert"]
    local: datetime | None = None
    zone: Zone | None = None
    keep_offset: bool = True
    delta: timedelta | None = None
    keep: Keep = "wall"

    def compute(self, current: Stamp | None) -> Stamp:
        if self.mode == "set" and self.local is not None:
            return apply_set(current, self.local, self.zone, keep_offset=self.keep_offset)
        if self.mode == "shift" and self.delta is not None:
            return apply_shift(current, self.delta)
        if self.mode == "zone" and self.zone is not None:
            return apply_zone(current, self.zone, self.keep)
        raise ValueError(f"incomplete {self.mode} edit")


@dataclass(frozen=True, slots=True)
class Skipped:
    id: uuid.UUID
    reason: str


@dataclass(frozen=True, slots=True)
class EditResult:
    updated: list[uuid.UUID]
    skipped: list[Skipped]


def _write(asset: Asset, stamp: Stamp, source: str, confidence: str) -> None:
    asset.taken_at_local = stamp.local
    asset.tz_offset_min = stamp.offset_min
    asset.taken_at_utc = stamp.utc
    asset.taken_at_source = source
    asset.taken_at_confidence = confidence


def edit_asset(asset: Asset, edit: Edit) -> bool:
    """Applies the edit to the loaded row. Returns whether anything was written; raises
    ``DateEditError`` when this asset cannot take it."""
    if edit.mode == "revert":
        if asset.taken_at_source != "user":
            return False  # nothing to revert
        if asset.taken_at_original is None:
            raise DateEditError("no_original")
        stamp, source, confidence = stamp_of_original(asset.taken_at_original)
        _write(asset, stamp, source or "upload-time", confidence or "low")
        asset.taken_at_original = None
        return True
    set_by_user(asset, edit.compute(current_stamp(asset)))
    return True


def set_by_user(asset: Asset, stamp: Stamp) -> None:
    """Writes ``stamp`` as the user's own date; the first time, what was there is kept."""
    if asset.taken_at_source != "user" and asset.taken_at_original is None:
        current = current_stamp(asset)
        if current is not None:
            asset.taken_at_original = current.snapshot(
                asset.taken_at_source, asset.taken_at_confidence
            )
    _write(asset, stamp, "user", "high")


def checked_stamp(local: datetime, offset_min: int | None, utc: datetime | None) -> Stamp:
    """A date from an import (OP-064). With an offset the instant follows from it; without one,
    ``utc`` may still say it. Raises ``DateEditError`` out of range."""
    stamp = _stamp(local, offset_min)
    return _checked(stamp if offset_min is not None else Stamp(local, None, utc))


async def lock_assets(
    db: AsyncSession, library_id: uuid.UUID, ids: Sequence[uuid.UUID]
) -> dict[uuid.UUID, Asset]:
    """The live assets of the library among ``ids``, locked in id order (no deadlocks between
    two overlapping bulk edits)."""
    if not ids:
        return {}
    await db.execute(select(func.set_config("lock_timeout", "10s", True)))
    rows = await db.scalars(
        select(Asset)
        .where(
            Asset.library_id == library_id,
            Asset.id.in_(list(ids)),
            Asset.trashed_at.is_(None),
            Asset.purge_requested_at.is_(None),
        )
        .order_by(Asset.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    return {a.id: a for a in rows}


def edit_locked(
    assets: dict[uuid.UUID, Asset], requested: Sequence[uuid.UUID], edit: Edit
) -> EditResult:
    """Runs ``edit`` over locked assets. ``requested`` ids that are not among them are skipped
    ``not_found``; each asset's error skips only that asset."""
    updated: list[uuid.UUID] = []
    skipped = [Skipped(i, "not_found") for i in requested if i not in assets]
    for asset_id, asset in assets.items():
        try:
            if edit_asset(asset, edit):
                updated.append(asset_id)
        except DateEditError as exc:
            skipped.append(Skipped(asset_id, exc.reason))
    return EditResult(updated, skipped)
