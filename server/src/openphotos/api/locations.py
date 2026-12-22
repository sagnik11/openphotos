"""Setting the location of photos (OP-047): ``PATCH /api/assets/{id}/location``,
``POST /api/assets/location`` and what the user could choose.

The contract is in server/README.md, "Setting locations". Owner only: every route works on the
caller's own library, so an asset of someone else's (a shared album's included) answers 404, or
``not_found`` in ``skipped``, and is in no suggestion. A RAW+JPEG pair is edited together. The new
place name is assigned in the same transaction, so the answer and the first refetch have it.
"""

import uuid
from collections.abc import Iterable
from datetime import date
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import Field, field_validator
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from openphotos.api.dates import BulkResult, SkippedOut
from openphotos.api.errors import error_responses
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
from openphotos.api.places import (
    CREDIT,
    Latitude,
    Longitude,
    PersonalPlaceRef,
    PlaceAttribution,
    PlaceOut,
    Places,
    describe_positions,
)
from openphotos.api.schemas import ApiModel, RequestModel
from openphotos.auth.deps import Db
from openphotos.library import locations as service
from openphotos.library.dates import lock_assets
from openphotos.library.listing import last_seq
from openphotos.library.locations import Located, LocationEdit, Position
from openphotos.library.pairs import display_ids, with_partners
from openphotos.library.place_assign import assign_places
from openphotos.library.rows import AssetRow
from openphotos.places.gazetteer import Gazetteer

router = APIRouter(
    tags=["library"],
    dependencies=[Depends(require_keys_ready)],
    responses=error_responses(401, 404, 409),
)

MAX_DAYS = 100


# --- Editing ----------------------------------------------------------------------------------


class SetLocation(RequestModel):
    mode: Literal["set"]
    lat: Latitude
    lon: Longitude


class RemoveLocation(RequestModel):
    mode: Literal["remove"]


class ResetLocation(RequestModel):
    mode: Literal["reset"]  # back to what the file says


LocationBody = Annotated[SetLocation | RemoveLocation | ResetLocation, Field(discriminator="mode")]


class _Bulk(RequestModel):
    asset_ids: list[uuid.UUID] = Field(min_length=1, max_length=MAX_IDS)


class BulkSetLocation(_Bulk, SetLocation):
    pass


class BulkRemoveLocation(_Bulk, RemoveLocation):
    pass


class BulkResetLocation(_Bulk, ResetLocation):
    pass


BulkLocationBody = Annotated[
    BulkSetLocation | BulkRemoveLocation | BulkResetLocation, Field(discriminator="mode")
]


def _edit(body: SetLocation | RemoveLocation | ResetLocation) -> LocationEdit:
    if isinstance(body, SetLocation):
        return LocationEdit("set", Position(body.lat, body.lon))
    return LocationEdit(body.mode)


async def _apply(
    db: AsyncSession, gazetteer: Gazetteer | None, assets: dict[uuid.UUID, Any], edit: LocationEdit
) -> list[uuid.UUID]:
    changed = await service.edit_locked(db, assets, edit)
    if gazetteer is not None:  # without one the worker's backfill has nothing to do either
        await assign_places(db, gazetteer, changed)
    return changed


@router.patch(
    "/assets/{asset_id}/location", response_model=AssetRow, responses=error_responses(412, 422)
)
async def edit_location(
    asset_id: str,
    body: LocationBody,
    lib: Lib,
    db: Db,
    gazetteer: Places,
    response: Response,
    if_match: IfMatch = None,
) -> AssetRow:
    """Sets, removes or resets where one photo was taken. Optional ``If-Match: "<rev>"``: a stale
    revision answers 412 ``conflict`` with the current row. Returns the row and ``ETag``."""
    ident = _parse_id(asset_id)
    ident = (await display_ids(db, lib.library_id, [ident]))[ident]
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
        await _apply(db, gazetteer, assets, _edit(body))
        await db.commit()
    except DBAPIError as exc:
        await db.rollback()
        raise _busy(exc) or exc from None
    row = await _row(db, lib, ident)
    response.headers["ETag"] = f'"{row.rev}"'
    return row


@router.post("/assets/location", response_model=BulkResult, responses=error_responses(422))
async def edit_locations(body: BulkLocationBody, lib: Lib, db: Db, gazetteer: Places) -> BulkResult:
    """Sets (one position for all), removes or resets the location of up to 1000 assets. Ids that
    are not the user's are skipped ``not_found``; the rest are changed. ``count`` is photos changed
    (a RAW+JPEG pair is one); a photo that was already so is in neither."""
    requested = list(dict.fromkeys(body.asset_ids))
    try:
        ids = await with_partners(db, lib.library_id, requested)
        assets = await lock_assets(db, lib.library_id, ids)
        changed = await _apply(db, gazetteer, assets, _edit(body))
        photos = set((await display_ids(db, lib.library_id, changed)).values())
        await db.commit()
        token = await last_seq(db, lib.library_id)
    except DBAPIError as exc:
        await db.rollback()
        raise _busy(exc) or exc from None
    return BulkResult(
        count=len(photos),
        skipped=[SkippedOut(id=i, reason="not_found") for i in requested if i not in assets],
        sync_token=str(token),
    )


# --- Suggesting -------------------------------------------------------------------------------


class SuggestedLocation(ApiModel):
    lat: float
    lon: float
    place: PlaceOut | None  # null far from any place
    personal_places: list[PersonalPlaceRef]
    asset_id: uuid.UUID  # the photo that was taken there


class NearSuggestion(SuggestedLocation):
    # When that photo was taken: seconds after (negative: before) the closest of the asked ones.
    seconds: int


class NearIn(RequestModel):
    asset_ids: list[uuid.UUID] = Field(min_length=1, max_length=MAX_IDS)


class NearOut(ApiModel):
    suggestions: list[NearSuggestion]  # closest in time first, at most 3, one per place
    attribution: PlaceAttribution


class DaysIn(RequestModel):
    days: list[date] = Field(min_length=1, max_length=MAX_DAYS)

    @field_validator("days")
    @classmethod
    def _range(cls, value: list[date]) -> list[date]:
        if any(not 1900 <= d.year < 2100 for d in value):
            raise ValueError("days must be between 1900 and 2099")
        return value


class DaySuggestionOut(SuggestedLocation):
    day: date
    count: int  # the photos of that day that have a location, all around this place


class DaysOut(ApiModel):
    days: list[DaySuggestionOut]  # newest first; a day without a suggestion is not listed
    attribution: PlaceAttribution


async def _described(
    db: AsyncSession, lib: Lib, gazetteer: Gazetteer | None, photos: Iterable[Located]
) -> dict[uuid.UUID, dict[str, Any]]:
    found = list(photos)
    names = await describe_positions(
        db, lib.library_id, gazetteer, [(p.lat, p.lon, p.place_id) for p in found]
    )
    return {
        p.id: {
            "lat": p.lat,
            "lon": p.lon,
            "place": place,
            "personal_places": personal,
            "asset_id": p.id,
        }
        for p, (place, personal) in zip(found, names, strict=True)
    }


@router.post("/assets/location/suggestions", response_model=NearOut, responses=error_responses(422))
async def suggest_locations(body: NearIn, lib: Lib, db: Db, gazetteer: Places) -> NearOut:
    """ "Same as...": where the user's own photos taken within two hours of these were taken.
    Changes nothing."""
    found = await service.near_in_time(db, lib.library_id, list(dict.fromkeys(body.asset_ids)))
    fields = await _described(db, lib, gazetteer, (s.photo for s in found))
    return NearOut(
        suggestions=[
            NearSuggestion(**fields[s.photo.id], seconds=round(s.gap.total_seconds()))
            for s in found
        ],
        attribution=CREDIT,
    )


@router.post("/assets/location/days", response_model=DaysOut, responses=error_responses(422))
async def suggest_days(body: DaysIn, lib: Lib, db: Db, gazetteer: Places) -> DaysOut:
    """For the "No location" view: the place of each day whose photos with a location were all
    taken around one. Changes nothing."""
    found = await service.by_day(db, lib.library_id, body.days)
    fields = await _described(db, lib, gazetteer, (s.photo for s in found))
    return DaysOut(
        days=[DaySuggestionOut(**fields[s.photo.id], day=s.day, count=s.count) for s in found],
        attribution=CREDIT,
    )
