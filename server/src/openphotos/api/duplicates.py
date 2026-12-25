"""Reviewing photos that look alike (OP-066). The rules are in ``openphotos.library.similar``.

* ``GET /api/duplicates``: the groups that wait for a review, as asset ids. The client reads the
  rows it shows with ``POST /api/assets/rows``. With smart search there are two kinds of groups:
  nearly identical photos, and similar shots of one scene (``openphotos.ml.shots``).
* ``POST /api/duplicates/resolve``: the user's decision about one group.

Only the caller's own library is compared and changed; photos of shared albums never are.
"""

import time
import uuid
from typing import Annotated, Any, Literal

import anyio
from fastapi import APIRouter, Depends, Request, Response
from pydantic import Field
from sqlalchemy.exc import DBAPIError

from openphotos.api.errors import api_error, error_responses
from openphotos.api.keys import require_keys_ready
from openphotos.api.library import Counted, Lib, _busy, _lock_timeout
from openphotos.api.schemas import ApiModel, RequestModel
from openphotos.auth.deps import AppSettings, Db
from openphotos.library import similar
from openphotos.ml import features, manifest, shots
from openphotos.ml.search import PATIENCE

router = APIRouter(
    prefix="/duplicates",
    tags=["duplicates"],
    dependencies=[Depends(require_keys_ready)],
    responses=error_responses(401, 403, 404, 409),
)

# In one answer; the rest follow when these are reviewed.
MAX_GROUPS = 500
# Comparing a large library takes a second of CPU: one at a time in this process.
_one_at_a_time = anyio.CapacityLimiter(1)

Ids = Annotated[list[uuid.UUID], Field(max_length=similar.MAX_GROUP)]


class GroupsOut(ApiModel):
    groups: list[list[uuid.UUID]] = Field(
        description="Photos that look alike, the latest group first; in a group the oldest first"
    )
    total_groups: int  # how many wait, also when not all are in this answer
    total_photos: int  # in all of them


class ShotsOut(GroupsOut):
    state: Literal["off", "loading", "ready"] = Field(
        description="off: smart search is; loading: ask again in a few seconds"
    )
    unseen: int  # photos that smart search has not looked at yet


class DuplicatesOut(GroupsOut):
    """Nearly identical photos, and apart from them similar shots. No photo is in two groups."""

    compared: int
    waiting: int  # photos that are not processed yet, so not compared
    shots: ShotsOut


def _groups(found: list[list[uuid.UUID]]) -> dict[str, Any]:
    return {
        "groups": found[:MAX_GROUPS],
        "total_groups": len(found),
        "total_photos": sum(len(g) for g in found),
    }


@router.get("", response_model=DuplicatesOut)
async def list_duplicates(
    request: Request, lib: Lib, db: Db, settings: AppSettings, response: Response
) -> DuplicatesOut:
    """Photos of the user's library that look alike, in groups. Videos and the trash are left out,
    and a RAW+JPEG pair is one photo. A group the user has kept is not listed again until another
    photo joins it. While ``shots.state`` is ``loading``, some groups can still become part of a
    group of similar shots."""
    hashes = await similar.read_hashes(db, lib.library_id)
    index, model = request.app.state.vector_index, manifest.model(features.SEARCH.name)
    state: Literal["off", "loading", "ready"] = "off"
    if features.SEARCH in features.available(settings):
        stamp = await shots.read_stamp(db, lib.library_id)
        if stamp is not None:
            whole = await index.refresh(
                db,
                request.app.state.keyring,
                lib.library_id,
                stamp,
                model,
                deadline=time.monotonic() + PATIENCE,
            )
            state = "ready" if whole and index.holds(lib.library_id) else "loading"
    await db.rollback()  # nothing to write; frees the connection before the CPU work

    def compare() -> shots.Found:
        if state != "ready":
            return shots.Found(near=similar.group_similar(hashes.photos), shots=[], unseen=0)
        blocks = index.blocks(lib.library_id)
        return shots.group_shots(hashes.photos, blocks, model.settings["shots"])

    found = await anyio.to_thread.run_sync(compare, limiter=_one_at_a_time)
    response.headers["Cache-Control"] = "private, no-store"
    return DuplicatesOut(
        **_groups(found.near),
        compared=len(hashes.photos),
        waiting=hashes.waiting,
        shots=ShotsOut(**_groups(found.shots), state=state, unseen=found.unseen),
    )


class ResolveIn(RequestModel):
    keep: Ids = Field(min_length=1)
    trash: Ids = Field(default_factory=list)


@router.post("/resolve", response_model=Counted, responses=error_responses(422, 503))
async def resolve_duplicates(body: ResolveIn, lib: Lib, db: Db) -> Counted:
    """Moves the photos in ``trash`` to the trash, with the other file of each RAW+JPEG pair, and
    remembers that those in ``keep`` were kept together. ``count`` says how many files moved. All
    or nothing: 409 ``keep_gone`` when a photo to keep is no longer in the library, 422
    ``keep_and_trash`` when a photo is on both lists. Other people's ids in ``trash`` are skipped.
    Undo is ``POST /api/assets/restore``."""
    try:
        await _lock_timeout(db)
        count = await similar.resolve(db, lib.library_id, body.keep, body.trash)
        await db.commit()
    except similar.KeepGone:
        await db.rollback()
        raise api_error(
            409, "keep_gone", "A photo you want to keep is no longer in your library. Reload."
        ) from None
    except similar.KeepAndTrash:
        await db.rollback()
        raise api_error(422, "keep_and_trash", "A photo cannot be kept and trashed.") from None
    except DBAPIError as exc:
        await db.rollback()
        raise _busy(exc) or exc from None
    return Counted(count=count)
