"""Smart search, people and text in photos: state, switches, the notice and deletion
(docs/design/search-and-people.md, sections 2, 6 and 7.1).

* ``GET /api/ml``: what there is, whether it is on, and how far it is with the caller's library.
* ``PUT /api/ml/server``: the owner's switches, pause, and "Continue" when the cost was asked about.
* ``PUT /api/ml/me``: people for the caller's own library.
* ``POST /api/ml/notice``: the caller has read the notice.
* ``POST /api/ml/search/delete``, ``POST /api/ml/people/delete``, ``POST /api/ml/text/delete``:
  switch off and delete.
* ``GET /api/assets/{id}/text``: what was read in a photo of the caller's own.

A feature the operator switched off does not exist here: ``available`` is false and its routes
answer 404.
"""

import uuid
from typing import Any, Literal

from fastapi import APIRouter, Depends, Request, Response
from pydantic import Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from openphotos.api.errors import api_error, error_responses
from openphotos.api.keys import get_store, require_keys_ready
from openphotos.api.library import Lib
from openphotos.api.schemas import ApiModel, RequestModel
from openphotos.auth.audit import audit
from openphotos.auth.deps import AppSettings, CurrentPrincipal, Db, Owner, reads_only
from openphotos.config import Settings
from openphotos.db.models import Asset
from openphotos.keys.sql import SqlKeyRepository
from openphotos.media import access
from openphotos.ml import erase, features, photo_text, progress
from openphotos.ml.features import (
    NOTICE_VERSION,
    PEOPLE,
    SEARCH,
    SETTING_PAUSED,
    TEXT,
    Feature,
    Overview,
)
from openphotos.storage.protocol import ObjectStore

router = APIRouter(
    prefix="/ml",
    tags=["smart search and people"],
    dependencies=[Depends(require_keys_ready)],
    responses=error_responses(401, 403, 404, 409),
)
photos = APIRouter(
    tags=["smart search and people"],
    dependencies=[Depends(require_keys_ready)],
    responses=error_responses(401, 403, 404, 409),
)

State = Literal["off", "waiting", "preparing", "indexing", "idle", "paused", "needs_ok", "failed"]

INDEXING_FOR = 120.0  # seconds since the last photo: longer, and the worker sleeps or is busy
PREPARING_FOR = 1200.0


class FeatureOut(ApiModel):
    available: bool
    on: bool | None = Field(None, description="The server's switch. Null for all but the owner")
    state: State = "off"
    done: int = Field(0, description="Photos of the caller's library that were looked at")
    total: int = Field(0, description="Also those that still wait for their preview")
    failed: int = 0
    cost_so_far_usd: float | None = Field(None, description="Owner only; null: price not known")
    cost_estimate_usd: float | None = Field(
        None, description="What the rest of the server's photos will cost. Owner only"
    )
    seconds_left: int | None = Field(
        None, description="Of the worker's time, with the other feature's and everybody's photos"
    )


class PeopleOut(FeatureOut):
    on_for_me: bool = False


class NoticeOut(ApiModel):
    version: int
    answered: bool


class MlOut(ApiModel):
    search: FeatureOut
    people: PeopleOut
    text: FeatureOut
    notice: NoticeOut


class ServerSwitches(RequestModel):
    search: bool | None = None
    people: bool | None = None
    text: bool | None = None
    paused: bool | None = None
    continue_: Literal[True, "search", "people", "text"] | None = Field(
        None,
        alias="continue",
        description="The owner agrees to the cost of this feature. True: of all that wait",
    )


class MySwitches(RequestModel):
    people: bool


class NoticeAnswer(RequestModel):
    version: int = Field(ge=1, le=NOTICE_VERSION)


class PeopleDeletion(RequestModel):
    scope: Literal["me", "server"]


class ErasedOut(ApiModel):
    faces: int
    people: int
    pictures: int
    vectors: int = Field(
        description="Of faces. For search: the photos and videos (a video has up to three). For "
        "text: the photos with text"
    )


def _state(feature: Feature, now: Overview, library_id: uuid.UUID) -> State:
    row = now.progress.get(feature.name)
    if not now.on(feature) or not now.on_for(feature, library_id):
        return "off"
    if now.paused:
        return "paused"
    state = row["state"] if row else None
    if state == progress.NEEDS_OK:
        return "needs_ok"
    mine = now.mine[feature.name]
    if mine.missing <= mine.failed:
        return "idle"
    if row is None:
        return "waiting"
    if state == progress.FAILED:
        return "failed"
    if state == progress.PREPARING and row["age"] < PREPARING_FOR:
        return "preparing"
    return "indexing" if state == progress.INDEXING and row["age"] < INDEXING_FOR else "waiting"


def _seconds_left(feature: Feature, now: Overview) -> int | None:
    """Until the last photo of the caller is done. Both features take turns on one worker, for
    everybody's photos, so for each photo that is left the other feature does one too, as long as it
    has some."""
    mine = now.mine[feature.name]
    each = progress.pace(now.progress.get(feature.name))
    if each is None or mine.missing <= mine.failed:
        return None
    left = max(mine.missing - mine.failed, now.left[feature.name])
    seconds = left * each
    for other in features.FEATURES:
        row = now.progress.get(other.name)
        if other is feature or not now.left.get(other.name) or not now.on(other):
            continue
        if row is None or row["state"] != progress.NEEDS_OK:
            seconds += min(left, now.left[other.name]) * (progress.pace(row) or each)
    return round(seconds)


def _describe(
    feature: Feature, now: Overview, settings: Settings, lib: Lib, *, owner: bool
) -> dict[str, Any]:
    if feature.name not in now.mine:
        return {"available": False}
    row, mine = now.progress.get(feature.name), now.mine[feature.name]
    state = _state(feature, now, lib.library_id)
    out: dict[str, Any] = {
        "available": True,
        "on": now.on(feature) if owner else None,
        "state": state,
        "done": mine.total - mine.missing,
        "total": mine.total,
        "failed": mine.failed,
    }
    if state in ("indexing", "waiting", "preparing"):
        out["seconds_left"] = _seconds_left(feature, now)
    if owner:
        out["cost_so_far_usd"] = row["cost_usd"] if row else None
        if now.left[feature.name] and state != "off":
            out["cost_estimate_usd"] = progress.cost_of(settings, row, now.left[feature.name])
    return out


async def _look(db: AsyncSession, settings: Settings, lib: Lib, *, owner: bool) -> MlOut:
    found = features.available(settings)
    now = await features.overview(
        db, found, library_id=lib.library_id, user_id=lib.user_id, server=True
    )
    people = _describe(PEOPLE, now, settings, lib, owner=owner)
    if people["available"]:
        people["on_for_me"] = now.on_for(PEOPLE, lib.library_id)
    answered = now.settings.get(features.notice_setting(lib.user_id))
    return MlOut(
        search=FeatureOut(**_describe(SEARCH, now, settings, lib, owner=owner)),
        people=PeopleOut(**people),
        text=FeatureOut(**_describe(TEXT, now, settings, lib, owner=owner)),
        notice=NoticeOut(
            version=NOTICE_VERSION,
            answered=isinstance(answered, int) and answered >= NOTICE_VERSION,
        ),
    )


def _require(feature: Feature, settings: Settings) -> None:
    if feature not in features.available(settings):
        raise api_error(404, "not_found", "This server does not have this feature.")


@router.get("", response_model=MlOut)
async def get_ml(principal: CurrentPrincipal, lib: Lib, db: Db, settings: AppSettings) -> MlOut:
    return await _look(db, settings, lib, owner=principal.user.role == "owner")


@router.put("/server", response_model=MlOut)
async def put_server(
    body: ServerSwitches, owner: Owner, lib: Lib, db: Db, settings: AppSettings
) -> MlOut:
    if not features.available(settings):
        raise api_error(404, "not_found", "This server does not have this feature.")
    repo, look = SqlKeyRepository(db), False
    for feature, on in ((SEARCH, body.search), (PEOPLE, body.people), (TEXT, body.text)):
        if on is None:
            continue
        _require(feature, settings)
        await repo.set_setting(feature.setting, on, actor_id=owner.user.id)
        audit(db, "ml.switched", actor_id=owner.user.id, target=feature.name, on=on)
        look = look or on
        if not on:
            await features.cancel_queued(db, [feature])
    if body.paused is not None:
        await repo.set_setting(SETTING_PAUSED, body.paused, actor_id=owner.user.id)
        audit(db, "ml.paused" if body.paused else "ml.resumed", actor_id=owner.user.id)
        look = look or not body.paused
        if body.paused:
            await features.cancel_queued(db, list(features.FEATURES))
    if body.continue_:
        found = features.available(settings)
        now = await features.overview(db, found, server=True)
        for feature in found:
            if body.continue_ is not True and body.continue_ != feature.name:
                continue
            row = now.progress.get(feature.name)
            if row is None or row["state"] != progress.NEEDS_OK:
                continue
            allowed = progress.allowance(settings, row, now.left[feature.name])
            await progress.set_state(db, feature, progress.INDEXING, allowance_usd=allowed)
            audit(
                db,
                "ml.cost_accepted",
                actor_id=owner.user.id,
                target=feature.name,
                up_to_usd=round(allowed, 2),
            )
            look = True
    if look:
        await features.arm_backfill(db)
    await db.commit()
    return await _look(db, settings, lib, owner=True)


@router.put("/me", response_model=MlOut)
async def put_me(
    body: MySwitches, principal: CurrentPrincipal, lib: Lib, db: Db, settings: AppSettings
) -> MlOut:
    _require(PEOPLE, settings)
    await SqlKeyRepository(db).set_setting(
        PEOPLE.library_setting(lib.library_id), body.people, actor_id=lib.user_id
    )
    if body.people:
        await features.arm_backfill(db)
    else:
        await features.cancel_queued(db, [PEOPLE], library_id=lib.library_id)
    await db.commit()
    return await _look(db, settings, lib, owner=principal.user.role == "owner")


@router.post("/notice", response_model=NoticeOut)
async def answer_notice(body: NoticeAnswer, lib: Lib, db: Db) -> NoticeOut:
    await SqlKeyRepository(db).set_setting(
        features.notice_setting(lib.user_id), body.version, actor_id=lib.user_id
    )
    await db.commit()
    return NoticeOut(version=NOTICE_VERSION, answered=body.version >= NOTICE_VERSION)


async def _erase(
    request: Request,
    db: AsyncSession,
    feature: Feature,
    *,
    actor_id: uuid.UUID,
    library_id: uuid.UUID | None,
) -> ErasedOut:
    """Switch off at that level (committed before anything goes, see ``ml.erase``), then delete."""
    setting = feature.setting if library_id is None else feature.library_setting(library_id)
    await SqlKeyRepository(db).set_setting(setting, False, actor_id=actor_id)
    await db.commit()
    gone = await erase.rows(db, feature, library_id)
    audit(
        db,
        "ml.deleted",
        actor_id=actor_id,
        target=feature.name,
        scope="server" if library_id is None else "library",
        faces=gone.faces,
        people=gone.people,
        vectors=gone.vectors,
    )
    if gone.pictures:
        await features.arm_backfill(db)  # deletes what this request does not get to
    await db.commit()
    if gone.pictures:
        store: ObjectStore | None = await get_store(request, db)
        if store is not None:
            cache = getattr(request.app.state, "ciphertext_cache", None)

            async def bucket() -> ObjectStore:
                return store

            await erase.loose_pictures(
                db,
                bucket,
                library_id=library_id,
                seconds=erase.REQUEST_SECONDS,
                evict=cache.evict if cache is not None else None,
            )
    return ErasedOut(
        faces=gone.faces, people=gone.people, pictures=gone.pictures, vectors=gone.vectors
    )


@router.post("/search/delete", response_model=ErasedOut)
async def delete_search(request: Request, owner: Owner, db: Db, settings: AppSettings) -> ErasedOut:
    _require(SEARCH, settings)
    erased = await _erase(request, db, SEARCH, actor_id=owner.user.id, library_id=None)
    request.app.state.vector_index.clear()
    return erased


@router.post("/text/delete", response_model=ErasedOut)
async def delete_text(request: Request, owner: Owner, db: Db, settings: AppSettings) -> ErasedOut:
    _require(TEXT, settings)
    erased = await _erase(request, db, TEXT, actor_id=owner.user.id, library_id=None)
    request.app.state.text_index.clear()
    return erased


class TextOut(ApiModel):
    text: str | None = Field(description="A line each. Null: none was found, or nobody looked yet")


@photos.get("/assets/{asset_id}/text", response_model=TextOut)
@reads_only
async def text_in_photo(
    asset_id: uuid.UUID,
    request: Request,
    response: Response,
    lib: Lib,
    db: Db,
    settings: AppSettings,
) -> TextOut:
    """Always null for a photo somebody shared with the caller."""
    response.headers["Cache-Control"] = "private, no-store"
    _require(TEXT, settings)
    mine = await db.scalar(
        select(features.switched_on(TEXT, lib.library_id)).where(
            Asset.id == asset_id,
            Asset.library_id == lib.library_id,
            Asset.purge_requested_at.is_(None),
        )
    )
    if mine is None and await access.readable_asset(db, lib.user_id, asset_id) is None:
        raise api_error(404, "not_found", "No such file.")
    if not mine:
        return TextOut(text=None)
    keyring = request.app.state.keyring
    found = await photo_text.texts_of(db, keyring, lib.library_id, [asset_id])
    return TextOut(text=found.get(asset_id))


@router.post("/people/delete", response_model=ErasedOut)
async def delete_people(
    body: PeopleDeletion,
    request: Request,
    principal: CurrentPrincipal,
    lib: Lib,
    db: Db,
    settings: AppSettings,
) -> ErasedOut:
    _require(PEOPLE, settings)
    if body.scope == "server" and principal.user.role != "owner":
        raise api_error(403, "forbidden", "Only the owner can delete the people of everybody.")
    return await _erase(
        request,
        db,
        PEOPLE,
        actor_id=lib.user_id,
        library_id=None if body.scope == "server" else lib.library_id,
    )
