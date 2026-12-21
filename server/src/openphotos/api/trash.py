"""The trash API (OP-031): list, restore, delete permanently, empty. The client contract is in
server/README.md, "Trash, purge and storage".

* ``GET /api/trash``: what is in the trash, newest trashed first, keyset paged, with the days left
  before the retention sweep deletes each item.
* ``POST /api/assets/restore``: takes assets (and the other file of each RAW+JPEG pair) out of the
  trash. ``POST /api/assets/trash`` (``api/library.py``) is its inverse.
* ``POST /api/trash/purge`` and ``POST /api/trash/empty``: delete for good. They answer 202: the
  assets are marked at once (they leave the trash list and their bytes stop being served) and the
  ``trash-purge`` job removes the bucket objects and then the rows.

Moving assets in or out of the trash changes them for the change feed and the live stream
(``/api/changes``, ``/api/events``), and touches the albums that hold them so album counts follow.
"""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy.exc import DBAPIError

from openphotos.api.errors import api_error, error_responses
from openphotos.api.keys import require_keys_ready
from openphotos.api.library import (
    AssetIds,
    Counted,
    Lib,
    Limit,
    _busy,  # pyright: ignore[reportPrivateUsage]
    _lock_timeout,  # pyright: ignore[reportPrivateUsage]
)
from openphotos.api.schemas import ApiModel
from openphotos.auth.deps import AppSettings, Db
from openphotos.library import purge, trash
from openphotos.library.listing import BadCursor
from openphotos.library.trash import TrashRow

router = APIRouter(
    tags=["trash"],
    dependencies=[Depends(require_keys_ready)],
    responses=error_responses(401, 404, 409),
)

EVICT_CHUNK = 1000


class TrashList(ApiModel):
    items: list[TrashRow]
    next_cursor: str | None  # null on the last page
    total: int  # items in the trash (a RAW+JPEG pair is one)
    retention_days: int  # the server's OPENPHOTOS_TRASH_RETENTION_DAYS


@router.get("/trash", response_model=TrashList, responses=error_responses(400))
async def list_trash(
    lib: Lib,
    db: Db,
    settings: AppSettings,
    limit: Limit = trash.DEFAULT_LIMIT,
    cursor: Annotated[str | None, Query(max_length=512)] = None,
) -> TrashList:
    """The trash, newest trashed first: (trashedAt desc, id desc), 100 rows by default."""
    try:
        page = await trash.list_trash(
            db,
            lib.library_id,
            retention_days=settings.trash_retention_days,
            limit=limit,
            cursor=cursor,
        )
    except BadCursor:
        raise api_error(400, "bad_cursor", "This page link is not valid. Reload.") from None
    return TrashList(
        items=page.items,
        next_cursor=page.next_cursor,
        total=page.total,
        retention_days=settings.trash_retention_days,
    )


@router.post("/assets/restore", response_model=Counted)
async def restore_assets(body: AssetIds, lib: Lib, db: Db) -> Counted:
    """Takes the assets out of the trash, with the other file of each RAW+JPEG pair. Ids that are
    not in the trash (not the user's, not trashed, already being deleted) are skipped; ``count``
    says how many files came back."""
    try:
        await _lock_timeout(db)
        restored = await trash.restore(db, lib.library_id, body.asset_ids)
        await db.commit()
    except DBAPIError as exc:
        await db.rollback()
        raise _busy(exc) or exc from None
    return Counted(count=len(restored))


async def _evict(request: Request, db: Db, lib: Lib, ids: list[uuid.UUID]) -> None:
    """Drops the marked assets' derivatives from this process's ciphertext cache (the purge job
    removes the files the worker can reach as well, once the objects are gone)."""
    cache = getattr(request.app.state, "ciphertext_cache", None)
    if cache is None:
        return
    for start in range(0, len(ids), EVICT_CHUNK):
        cache.evict(
            await purge.derivative_keys(db, lib.library_id, ids[start : start + EVICT_CHUNK])
        )


async def _purge(request: Request, db: Db, lib: Lib, ids: list[uuid.UUID] | None) -> Counted:
    try:
        await _lock_timeout(db)
        marked = await trash.request_purge(db, lib.library_id, ids)
        if marked:
            await purge.enqueue_purge(db, lib.library_id)
        await db.commit()
    except DBAPIError as exc:
        await db.rollback()
        raise _busy(exc) or exc from None
    await _evict(request, db, lib, marked)
    return Counted(count=len(marked))


@router.post("/trash/purge", response_model=Counted, status_code=202)
async def purge_assets(request: Request, body: AssetIds, lib: Lib, db: Db) -> Counted:
    """Deletes trashed assets permanently, with the other file of each pair. Only assets that are
    in the trash can be named: anything else is skipped, so this cannot touch a live photo.
    ``count`` is how many files were marked; the bucket is cleaned in the background."""
    return await _purge(request, db, lib, body.asset_ids)


@router.post("/trash/empty", response_model=Counted, status_code=202)
async def empty_trash(request: Request, lib: Lib, db: Db) -> Counted:
    """Deletes everything in the trash permanently. ``count`` is how many files were marked."""
    return await _purge(request, db, lib, None)
