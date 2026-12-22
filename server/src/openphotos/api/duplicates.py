"""Reviewing photos that look alike (OP-066). The rules are in ``openphotos.library.similar``.

* ``GET /api/duplicates``: the groups that wait for a review, as asset ids. The client reads the
  rows it shows with ``POST /api/assets/rows``.
* ``POST /api/duplicates/resolve``: the user's decision about one group.

Only the caller's own library is compared and changed; photos of shared albums never are.
"""

import uuid
from typing import Annotated

import anyio
from fastapi import APIRouter, Depends, Response
from pydantic import Field
from sqlalchemy.exc import DBAPIError

from openphotos.api.errors import api_error, error_responses
from openphotos.api.keys import require_keys_ready
from openphotos.api.library import Counted, Lib, _busy, _lock_timeout
from openphotos.api.schemas import ApiModel, RequestModel
from openphotos.auth.deps import Db
from openphotos.library import similar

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


class DuplicatesOut(ApiModel):
    groups: list[list[uuid.UUID]] = Field(
        description="Photos that look alike, the latest group first; in a group the oldest first"
    )
    total_groups: int  # how many wait, also when not all are in this answer
    total_photos: int  # in all of them
    compared: int
    waiting: int  # photos that are not processed yet, so not compared


@router.get("", response_model=DuplicatesOut)
async def list_duplicates(lib: Lib, db: Db, response: Response) -> DuplicatesOut:
    """Photos of the user's library that look alike, in groups. Videos and the trash are left out,
    and a RAW+JPEG pair is one photo. A group the user has kept is not listed again until another
    photo joins it."""
    hashes = await similar.read_hashes(db, lib.library_id)
    await db.rollback()  # nothing to write; frees the connection before the CPU work
    groups = await anyio.to_thread.run_sync(
        similar.group_similar, hashes.photos, limiter=_one_at_a_time
    )
    response.headers["Cache-Control"] = "private, no-store"
    return DuplicatesOut(
        groups=groups[:MAX_GROUPS],
        total_groups=len(groups),
        total_photos=sum(len(g) for g in groups),
        compared=len(hashes.photos),
        waiting=hashes.waiting,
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
