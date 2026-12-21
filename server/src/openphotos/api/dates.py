"""Correcting capture dates (OP-042): ``PATCH /api/assets/{id}`` and ``POST /api/assets/dates``.

The contract is in server/README.md, "Correcting dates". Owner only: both routes are scoped to
the caller's own library, so an asset of someone else's (a shared album's included) answers 404.
A RAW+JPEG pair is edited together. The change goes through the same row triggers as any edit:
``rev`` moves, the timeline key follows, and the change feed and event stream report the asset
(and the albums that hold it, whose order and cover may change).
"""

import uuid
from datetime import datetime, timedelta
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import Field, field_validator, model_validator
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from openphotos.api.errors import api_error, error_responses
from openphotos.api.keys import require_keys_ready
from openphotos.api.library import (
    MAX_IDS,
    IfMatch,
    Lib,
    _busy,
    _matches,
    _not_found,
    _parse_id,
    _row,
)
from openphotos.api.schemas import ApiModel, RequestModel
from openphotos.auth.deps import Db
from openphotos.library.dates import (
    Edit,
    EditResult,
    Keep,
    Zone,
    check_offset,
    edit_locked,
    load_zone,
    lock_assets,
)
from openphotos.library.listing import last_seq
from openphotos.library.pairs import display_ids, with_partners
from openphotos.library.rows import AssetRow

router = APIRouter(
    tags=["library"],
    dependencies=[Depends(require_keys_ready)],
    responses=error_responses(401, 404, 409),
)

MAX_DAYS = 36500
MAX_HOURS = MAX_DAYS * 24
MAX_MINUTES = MAX_HOURS * 60


class TakenAtIn(RequestModel):
    """A wall clock plus, optionally, its zone.

    ``tzOffsetMin`` (minutes east of UTC) or ``timeZone`` (an IANA name, resolved at that wall
    clock, so daylight saving is right). Omit both to keep each photo's own offset; send
    ``tzOffsetMin: null`` to say the zone is unknown."""

    local: str = Field(description="YYYY-MM-DDTHH:MM[:SS], no zone")
    tz_offset_min: int | None = None
    time_zone: str | None = None

    @field_validator("local")
    @classmethod
    def _local(cls, value: str) -> str:
        try:
            parsed = datetime.fromisoformat(value)
        except ValueError:
            raise ValueError("local must be YYYY-MM-DDTHH:MM:SS") from None
        if parsed.tzinfo is not None:
            raise ValueError("local is a wall clock: leave the zone out (use tzOffsetMin)")
        return value

    @field_validator("tz_offset_min")
    @classmethod
    def _offset(cls, value: int | None) -> int | None:
        return None if value is None else check_offset(value)

    @field_validator("time_zone")
    @classmethod
    def _zone(cls, value: str | None) -> str | None:
        if value is not None:
            load_zone(value)
        return value

    @model_validator(mode="after")
    def _one_zone(self) -> "TakenAtIn":
        if self.time_zone is not None and self.tz_offset_min is not None:
            raise ValueError("give tzOffsetMin or timeZone, not both")
        return self

    def wall(self) -> datetime:
        return datetime.fromisoformat(self.local).replace(microsecond=0)

    def zone(self) -> Zone | None:
        if self.time_zone is not None:
            return Zone(name=self.time_zone)
        if "tz_offset_min" in self.model_fields_set:
            return Zone(offset_min=self.tz_offset_min)
        return None


def _set_edit(taken_at: TakenAtIn) -> Edit:
    return Edit(mode="set", local=taken_at.wall(), zone=taken_at.zone())


class DatePatch(RequestModel):
    # null: revert to the date the file said.
    taken_at: TakenAtIn | None


_STATUS = {
    "out_of_range": (422, "Dates must be between 1900 and 2099."),
    "no_original": (409, "The original date is not known for this photo."),
    "no_date": (409, "This photo has no date yet."),
    "unknown_instant": (409, "This photo's time zone is unknown."),
}


def _failure(reason: str) -> HTTPException:
    status, message = _STATUS.get(reason, (409, "This photo's date cannot be changed."))
    return api_error(status, reason if status == 409 else "invalid_date", message)


async def _run(
    db: AsyncSession, library_id: uuid.UUID, requested: list[uuid.UUID], edit: Edit
) -> EditResult:
    ids = await with_partners(db, library_id, requested)
    assets = await lock_assets(db, library_id, ids)
    return edit_locked(assets, requested, edit)


@router.patch("/assets/{asset_id}", response_model=AssetRow, responses=error_responses(412, 422))
async def patch_asset(
    asset_id: str, body: DatePatch, lib: Lib, db: Db, response: Response, if_match: IfMatch = None
) -> AssetRow:
    """Sets the capture date (``takenAt``), or with ``takenAt: null`` restores the extracted one.
    Optional ``If-Match: "<rev>"``: a stale revision answers 412 ``conflict`` with the current
    row. Returns the row and ``ETag``."""
    ident = _parse_id(asset_id)
    ident = (await display_ids(db, lib.library_id, [ident]))[ident]
    edit = _set_edit(body.taken_at) if body.taken_at is not None else Edit(mode="revert")
    try:
        ids = await with_partners(db, lib.library_id, [ident])
        assets = await lock_assets(db, lib.library_id, ids)
        main = assets.get(ident)
        if main is None:
            await db.rollback()
            raise _not_found()
        if not _matches(if_match, main.rev):
            current = await _row(db, lib, ident)
            await db.rollback()
            detail: dict[str, Any] = {
                "code": "conflict",
                "message": "This photo changed on another device.",
                "asset": current.model_dump(mode="json", by_alias=True),
            }
            raise HTTPException(status_code=412, detail=detail)
        result = edit_locked(assets, [ident], edit)
        failed = next((s for s in result.skipped if s.id == ident), None)
        if failed is not None:
            await db.rollback()
            raise _failure(failed.reason)
        await db.commit()
    except DBAPIError as exc:
        await db.rollback()
        raise _busy(exc) or exc from None
    row = await _row(db, lib, ident)
    response.headers["ETag"] = f'"{row.rev}"'
    return row


class _Bulk(RequestModel):
    asset_ids: list[uuid.UUID] = Field(min_length=1, max_length=MAX_IDS)


class BulkSet(_Bulk):
    mode: Literal["set"]
    taken_at: TakenAtIn


class BulkShift(_Bulk):
    mode: Literal["shift"]
    days: int = Field(default=0, ge=-MAX_DAYS, le=MAX_DAYS)
    hours: int = Field(default=0, ge=-MAX_HOURS, le=MAX_HOURS)
    minutes: int = Field(default=0, ge=-MAX_MINUTES, le=MAX_MINUTES)

    @model_validator(mode="after")
    def _nonzero(self) -> "BulkShift":
        if not (self.days or self.hours or self.minutes):
            raise ValueError("the shift is zero")
        return self


class BulkZone(_Bulk):
    mode: Literal["zone"]
    tz_offset_min: int | None = None
    time_zone: str | None = None
    keep: Keep  # wall: keep each photo's wall clock; instant: keep the moment

    @field_validator("tz_offset_min")
    @classmethod
    def _offset(cls, value: int | None) -> int | None:
        return None if value is None else check_offset(value)

    @field_validator("time_zone")
    @classmethod
    def _zone(cls, value: str | None) -> str | None:
        if value is not None:
            load_zone(value)
        return value

    @model_validator(mode="after")
    def _one(self) -> "BulkZone":
        if (self.tz_offset_min is None) == (self.time_zone is None):
            raise ValueError("give exactly one of tzOffsetMin and timeZone")
        return self


class BulkRevert(_Bulk):
    mode: Literal["revert"]


BulkBody = Annotated[BulkSet | BulkShift | BulkZone | BulkRevert, Field(discriminator="mode")]


class SkippedOut(ApiModel):
    id: uuid.UUID
    # not_found, no_date, unknown_instant, out_of_range, no_original
    reason: str


class BulkResult(ApiModel):
    count: int  # files changed (a RAW+JPEG pair counts two)
    skipped: list[SkippedOut]
    sync_token: str  # read after the commit: ask GET /api/changes?since= from here


def _bulk_edit(body: BulkSet | BulkShift | BulkZone | BulkRevert) -> Edit:
    if isinstance(body, BulkSet):
        return _set_edit(body.taken_at)
    if isinstance(body, BulkShift):
        return Edit(
            mode="shift",
            delta=timedelta(days=body.days, hours=body.hours, minutes=body.minutes),
        )
    if isinstance(body, BulkZone):
        zone = Zone(name=body.time_zone) if body.time_zone else Zone(offset_min=body.tz_offset_min)
        return Edit(mode="zone", zone=zone, keep=body.keep)
    return Edit(mode="revert")


@router.post("/assets/dates", response_model=BulkResult, responses=error_responses(422))
async def edit_dates(body: BulkBody, lib: Lib, db: Db) -> BulkResult:
    """Corrects the dates of up to 1000 assets at once: ``mode`` ``set`` (one date for all),
    ``shift`` (a signed duration), ``zone`` (the zone only) or ``revert``. Assets that cannot take
    the edit are listed in ``skipped`` and the rest are changed; ids that are not the
    user's are skipped ``not_found``."""
    edit = _bulk_edit(body)
    try:
        result = await _run(db, lib.library_id, list(dict.fromkeys(body.asset_ids)), edit)
        await db.commit()
        token = await last_seq(db, lib.library_id)
    except DBAPIError as exc:
        await db.rollback()
        raise _busy(exc) or exc from None
    return BulkResult(
        count=len(result.updated),
        skipped=[SkippedOut(id=s.id, reason=s.reason) for s in result.skipped],
        sync_token=str(token),
    )
