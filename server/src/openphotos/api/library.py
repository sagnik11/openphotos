"""The library API (OP-030): listing, incremental sync, favorites, trash and albums.

Routes (the client contract is in server/README.md, "Library API"):

* ``GET /api/library``: counts and the current sync token.
* ``GET /api/assets``: one page of the timeline (``favorite``, ``album``, ``limit``, ``cursor``).
  ``POST /api/assets/query`` takes the same filter in a JSON body plus ``q`` (file-name search),
  so search text does not end up in proxy access logs (03-architecture.md section 11).
* ``GET /api/changes?since=n``: what changed after sync token ``n``, tombstones included.
* ``PUT`` / ``DELETE /api/assets/{id}/favorite``: optional ``If-Match: "<rev>"``; a stale
  revision answers 412 ``conflict`` with the current row.
* ``POST /api/assets/trash``: moves assets to the trash (soft delete). Listing the trash, restore,
  permanent delete and the storage meter are in ``api/trash.py`` and ``api/usage.py`` (OP-031).
* ``POST /api/assets/{id}/retry``: re-queues the failed processing of an asset.
* ``/api/albums``: list, create, rename or set the cover, delete, add and remove assets, and
  change the manual order.

Every route needs a signed-in user and finished key setup, like the media routes. Everything is
scoped to the user's library, and what only reads also to the shared library if they belong to it
(``openphotos.sharing.library``; ``LibraryRef.others``): any other asset or album of another library
answers 404, the same as one that does not exist. The exception is an album shared with the user
(SHR-5, server/README.md "Album sharing"): ``GET /api/albums/{id}`` and the listing with ``album``
work for its recipients, and a ``contributor`` may add and remove assets of their own library and
change the album's manual order. Changing the album itself
stays with its owner (403 ``owner_only``); a ``viewer`` adding or removing gets 403 ``read_only``.
"""

import uuid
from dataclasses import dataclass
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, Response
from pydantic import Field, StringConstraints
from sqlalchemy import func, select, update
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from openphotos.api.compress import compressed
from openphotos.api.errors import api_error, error_responses
from openphotos.api.filters import FilterBody, FilterParams, prepare_filter
from openphotos.api.keys import StorageState, require_keys_ready, storage_state
from openphotos.api.schemas import ApiModel, RequestModel
from openphotos.api.uploads import UserId
from openphotos.auth.deps import AppSettings, CurrentPrincipal, Db, reads_only
from openphotos.auth.library import library_of
from openphotos.db.models import Album, Asset, AssetVideo, Job
from openphotos.jobs import queue
from openphotos.library import albums as album_service
from openphotos.library import order as album_order
from openphotos.library.albums import AlbumOut
from openphotos.library.changes import CursorAhead, changes_since
from openphotos.library.filters import DEFAULT_SORT, Filter, Sort
from openphotos.library.listing import (
    DEFAULT_LIMIT,
    MAX_LIMIT,
    BadCursor,
    count_of,
    list_assets,
    seq_of,
)
from openphotos.library.pairs import album_scope, display_ids, with_partners
from openphotos.library.rows import AssetRow, load_rows
from openphotos.ml.features import PEOPLE
from openphotos.sharing.access import AlbumAccess, album_access
from openphotos.sharing.cleaning import enqueue_album_check
from openphotos.sharing.library import read_others
from openphotos.sharing.views import album_view

router = APIRouter(
    tags=["library"],
    dependencies=[Depends(require_keys_ready)],
    responses=error_responses(401, 403, 404, 409),
)

MAX_IDS = 1000
LOCK_TIMEOUT = "10s"  # a processing job holds the asset row while it decodes


@dataclass(frozen=True)
class LibraryRef:
    user_id: uuid.UUID
    library_id: uuid.UUID
    people: bool = True  # False: the operator has switched them off (``OPENPHOTOS_FACES``)
    # The libraries of the others in the shared library, for listings. Not a permission: that is
    # asked in every statement (``openphotos.sharing.library``).
    others: tuple[uuid.UUID, ...] = ()


async def current_library(
    user_id: UserId, principal: CurrentPrincipal, db: Db, settings: AppSettings
) -> LibraryRef:
    library_id = principal.library_id or await library_of(db, user_id)
    if library_id is None:  # current_user_id has just made sure it exists
        raise api_error(404, "not_found", "No library.")
    others = principal.others
    if others is None:
        others = await read_others(db, user_id)
    return LibraryRef(user_id, library_id, people=PEOPLE.allowed(settings), others=others)


Lib = Annotated[LibraryRef, Depends(current_library)]


def _not_found(what: str = "file") -> HTTPException:
    return api_error(404, "not_found", f"No such {what}.")


def _parse_id(raw: str, what: str = "file") -> uuid.UUID:
    try:
        return uuid.UUID(raw)
    except ValueError:
        raise _not_found(what) from None


def _busy(exc: DBAPIError) -> HTTPException | None:
    if getattr(exc.orig, "sqlstate", None) == "55P03":  # lock_not_available
        return api_error(
            503, "busy", "This item is being processed. Try again.", headers={"Retry-After": "2"}
        )
    return None


async def _lock_timeout(db: AsyncSession) -> None:
    await db.execute(select(func.set_config("lock_timeout", LOCK_TIMEOUT, True)))


# --- Listing ----------------------------------------------------------------------------------


class AssetPage(ApiModel):
    items: list[AssetRow]
    next_cursor: str | None  # null on the last page
    # Pass to GET /api/changes?since= to get every change after this page was read.
    sync_token: str


class LibrarySummary(ApiModel):
    assets: int  # not in the trash; in the shared library also those of the others
    favorites: int
    albums: int
    sync_token: str
    storage: StorageState = Field(
        description="Whether uploads have a bucket to go to: connected; not_connected (the owner "
        "has not connected one); unreadable (one is saved but cannot be opened with this server's "
        "keys). The bucket itself is not asked"
    )


Limit = Annotated[int, Query(ge=1, le=MAX_LIMIT, description="Rows per page")]


async def _page(
    db: AsyncSession,
    lib: LibraryRef,
    flt: Filter,
    limit: int,
    cursor: str | None,
    sort: str,
    *,
    mine: bool,
):
    others = () if mine else lib.others
    flt = await prepare_filter(
        db, lib.user_id, lib.library_id, flt, others=others, people=lib.people
    )
    try:
        page = await list_assets(db, lib.library_id, flt, limit=limit, cursor=cursor, sort=sort)
    except BadCursor:
        raise api_error(400, "bad_cursor", "This page link is not valid. Reload.") from None
    return AssetPage(
        items=page.items, next_cursor=page.next_cursor, sync_token=str(page.sync_token)
    )


@router.get("/library", response_model=LibrarySummary)
@reads_only
async def library_summary(lib: Lib, db: Db, request: Request) -> LibrarySummary:
    counted = await db.execute(
        select(
            seq_of(lib.library_id),
            select(func.count())
            .select_from(Album)
            .where(Album.library_id == lib.library_id)
            .scalar_subquery(),
            count_of(lib.library_id, Filter(libraries=lib.others)),
            count_of(lib.library_id, Filter(favorite=True)),
        )
    )
    token, albums, assets, favorites = counted.one()
    return LibrarySummary(
        assets=assets,
        favorites=favorites,
        albums=albums,
        sync_token=str(token or 0),
        storage=await storage_state(request, db),
    )


class AssetListParams(FilterParams):
    """``GET /api/assets``: the shared filter as query parameters, plus paging and the order."""

    limit: int = Field(default=DEFAULT_LIMIT, ge=1, le=MAX_LIMIT, description="Rows per page")
    cursor: Annotated[str, StringConstraints(max_length=512)] | None = None
    sort: Sort = DEFAULT_SORT
    mine: bool = Field(default=False, description="Without other people's photos")


@router.get("/assets", response_model=AssetPage, responses=error_responses(400))
@reads_only
@compressed
async def list_library(lib: Lib, db: Db, params: Annotated[AssetListParams, Query()]) -> AssetPage:
    """The listing, newest capture first by default: (takenAt desc, id desc), 100 rows a page.
    The filter and `sort` are documented in server/README.md, "Filters and facets"."""
    return await _page(
        db, lib, params.to_filter(), params.limit, params.cursor, params.sort, mine=params.mine
    )


class AssetQuery(FilterBody):
    limit: int = Field(default=DEFAULT_LIMIT, ge=1, le=MAX_LIMIT)
    cursor: Annotated[str, StringConstraints(max_length=512)] | None = None
    sort: Sort = DEFAULT_SORT
    mine: bool = False  # without the photos of others in the shared library


@router.post("/assets/query", response_model=AssetPage, responses=error_responses(400))
@reads_only
@compressed
async def query_library(body: AssetQuery, lib: Lib, db: Db) -> AssetPage:
    return await _page(
        db, lib, body.to_filter(), body.limit, body.cursor, body.sort, mine=body.mine
    )


class ChangesOut(ApiModel):
    assets: list[AssetRow]  # added or changed: replace what you hold
    removed_assets: list[uuid.UUID]  # deleted or moved to the trash
    albums: list[AlbumOut]
    removed_albums: list[uuid.UUID]
    next: str  # the sync token to ask with next time
    more: bool  # true: ask again right away with ``next``


@router.get("/changes", response_model=ChangesOut, responses=error_responses(410))
@reads_only
@compressed
async def library_changes(
    lib: Lib,
    db: Db,
    since: Annotated[int, Query(ge=0, description="A sync token from a page or a change")],
    limit: Annotated[int, Query(ge=1, le=2000)] = 500,
) -> ChangesOut:
    try:
        changes = await changes_since(db, lib.library_id, since, limit=limit)
    except CursorAhead:
        raise api_error(
            410, "sync_reset", "The library has changed in a way that needs a reload."
        ) from None
    return ChangesOut(
        assets=changes.assets,
        removed_assets=changes.removed_assets,
        albums=changes.albums,
        removed_albums=changes.removed_albums,
        next=str(changes.next),
        more=changes.more,
    )


# --- Favorites, trash, retry ------------------------------------------------------------------


def _matches(if_match: str | None, rev: int) -> bool:
    if if_match is None:
        return True
    for tag in if_match.split(","):
        tag = tag.strip()
        if tag == "*":
            return True
        if tag.startswith("W/"):
            tag = tag[2:]
        if tag.strip('"') == str(rev):
            return True
    return False


async def _row(db: AsyncSession, lib: LibraryRef, asset_id: uuid.UUID) -> AssetRow:
    rows = await load_rows(db, lib.library_id, [asset_id], include_hidden=True)
    if not rows:
        raise _not_found()
    return rows[0]


async def _set_favorite(
    db: AsyncSession, lib: LibraryRef, raw_id: str, value: bool, if_match: str | None, out: Response
) -> AssetRow:
    asset_id = _parse_id(raw_id)
    # The RAW of a pair is not shown on its own: its favorite is the JPEG's.
    asset_id = (await display_ids(db, lib.library_id, [asset_id]))[asset_id]
    try:
        await _lock_timeout(db)
        rev = await db.scalar(
            select(Asset.rev)
            .where(
                Asset.id == asset_id,
                Asset.library_id == lib.library_id,
                Asset.trashed_at.is_(None),
            )
            .with_for_update()
        )
        if rev is None:
            raise _not_found()
        if not _matches(if_match, rev):
            current = await _row(db, lib, asset_id)
            await db.rollback()
            detail: dict[str, Any] = {
                "code": "conflict",
                "message": "This photo changed on another device.",
                "asset": current.model_dump(mode="json", by_alias=True),
            }
            raise HTTPException(status_code=412, detail=detail)
        await db.execute(update(Asset).where(Asset.id == asset_id).values(favorite=value))
        await db.commit()
    except DBAPIError as exc:
        await db.rollback()
        raise _busy(exc) or exc from None
    row = await _row(db, lib, asset_id)
    out.headers["ETag"] = f'"{row.rev}"'
    return row


IfMatch = Annotated[str | None, Header(description='The row\'s rev, e.g. "3"')]


@router.put("/assets/{asset_id}/favorite", response_model=AssetRow, responses=error_responses(412))
async def add_favorite(
    asset_id: str, lib: Lib, db: Db, response: Response, if_match: IfMatch = None
) -> AssetRow:
    return await _set_favorite(db, lib, asset_id, True, if_match, response)


@router.delete(
    "/assets/{asset_id}/favorite", response_model=AssetRow, responses=error_responses(412)
)
async def remove_favorite(
    asset_id: str, lib: Lib, db: Db, response: Response, if_match: IfMatch = None
) -> AssetRow:
    return await _set_favorite(db, lib, asset_id, False, if_match, response)


class AssetIds(RequestModel):
    asset_ids: list[uuid.UUID] = Field(min_length=1, max_length=MAX_IDS)


class Counted(ApiModel):
    count: int


@router.post("/assets/trash", response_model=Counted)
async def trash_assets(body: AssetIds, lib: Lib, db: Db) -> Counted:
    """Moves the assets to the trash, with the other file of each RAW+JPEG pair. Ids that are
    not the user's, or already in the trash, are skipped; ``count`` says how many files moved."""
    try:
        await _lock_timeout(db)
        ids = await with_partners(db, lib.library_id, body.asset_ids)
        result = await db.execute(
            update(Asset)
            .where(
                Asset.library_id == lib.library_id,
                Asset.id.in_(ids),
                Asset.trashed_at.is_(None),
            )
            .values(trashed_at=func.now())
            .returning(Asset.id)
        )
        moved = list(result.scalars())
        count = len(moved)
        await album_service.touch_albums_of(db, lib.library_id, moved)
        await db.commit()
    except DBAPIError as exc:
        await db.rollback()
        raise _busy(exc) or exc from None
    return Counted(count=count)


@router.post("/assets/{asset_id}/retry", response_model=AssetRow)
async def retry_asset(asset_id: str, lib: Lib, db: Db) -> AssetRow:
    """Runs the failed processing stages of the asset again (after limits were raised, or a
    decoder was fixed). 409 ``nothing_to_retry`` when nothing failed."""
    ident = _parse_id(asset_id)
    exists = await db.scalar(
        select(Asset.id).where(
            Asset.id == ident, Asset.library_id == lib.library_id, Asset.trashed_at.is_(None)
        )
    )
    if exists is None:
        raise _not_found()
    jobs = list(
        await db.scalars(
            select(Job.id).where(Job.asset_id == ident, Job.status.in_(("dead", "cancelled")))
        )
    )
    retried = [job for job in jobs if await queue.retry(db, job)]
    if not retried:
        await db.rollback()
        raise api_error(409, "nothing_to_retry", "Nothing failed for this file.")
    await db.execute(
        update(Asset)
        .where(Asset.id == ident, Asset.preview_status == "failed")
        .values(preview_status=None, preview_error=None)
    )
    # A failed video proxy shows as failed until the job writes its outcome: back to pending.
    await db.execute(
        update(AssetVideo)
        .where(AssetVideo.asset_id == ident, AssetVideo.proxy_status == "failed")
        .values(proxy_status="pending", proxy_reason=None)
    )
    await db.commit()
    return await _row(db, lib, ident)


# --- Albums -----------------------------------------------------------------------------------

AlbumName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]


class AlbumCreate(RequestModel):
    name: AlbumName
    asset_ids: list[uuid.UUID] = Field(default_factory=list, max_length=MAX_IDS)


class AlbumPatch(RequestModel):
    name: AlbumName | None = None
    # A photo of the album to use as its cover; null goes back to the newest photo.
    cover_asset_id: uuid.UUID | None = None


async def _access(db: AsyncSession, lib: LibraryRef, raw_id: str) -> AlbumAccess:
    """The album as the user may use it: theirs, or shared with them; else 404."""
    access = await album_access(db, lib.user_id, lib.library_id, _parse_id(raw_id, "album"))
    if access is None:
        raise _not_found("album")
    return access


async def _album(db: AsyncSession, lib: LibraryRef, raw_id: str) -> Album:
    """An album the user owns: 404 when it is not visible, 403 ``owner_only`` when it is only
    shared with them."""
    access = await _access(db, lib, raw_id)
    if not access.is_owner:
        raise api_error(403, "owner_only", "Only the album's owner can do this.")
    return access.album


async def _contributable(db: AsyncSession, lib: LibraryRef, raw_id: str) -> AlbumAccess:
    access = await _access(db, lib, raw_id)
    if not access.can_contribute:
        raise api_error(403, "read_only", "This album is shared with you to view only.")
    return access


async def _checked_assets(
    db: AsyncSession, lib: LibraryRef, asset_ids: list[uuid.UUID]
) -> list[uuid.UUID]:
    wanted = list(dict.fromkeys(asset_ids))
    owned = await album_service.owned_assets(db, lib.library_id, wanted)
    if len(owned) != len(wanted):
        raise _not_found()
    # Albums hold the displayed file of a RAW+JPEG pair.
    shown = await display_ids(db, lib.library_id, wanted)
    return list(dict.fromkeys(shown[i] for i in wanted))


async def put_in(db: AsyncSession, album: Album, ids: list[uuid.UUID]) -> int:
    """Adds checked assets to an album the user may add to; returns how many were new. Does not
    commit."""
    count = await album_service.add_assets(db, album.library_id, album.id, ids)
    if count:
        await enqueue_album_check(db, album.id)  # if it is shared (OP-063)
    return count


async def take_out(
    db: AsyncSession, lib: LibraryRef, access: AlbumAccess, asset_ids: list[uuid.UUID]
) -> int:
    """Takes assets out of an album the user may change: the owner any, a contributor only those of
    their own library (others' ids are skipped). Does not commit."""
    # Either file of a pair may hold the membership.
    if access.is_owner:
        ids = await with_partners(db, None, asset_ids)
    else:
        ids = await with_partners(db, lib.library_id, asset_ids)
        ids = list(await album_service.own_assets(db, lib.library_id, ids))
    return await album_service.remove_assets(db, access.album.library_id, access.album.id, ids)


async def _checked_cover(
    db: AsyncSession, lib: LibraryRef, album_id: uuid.UUID, asset_id: uuid.UUID
) -> uuid.UUID:
    """The cover must be a photo in the album (not in the trash), including a contributor's photo
    in a shared album. 422 ``cover_not_in_album`` for one of the user's own that is not in it;
    404 for a photo the user cannot see at all."""
    member = await db.scalar(
        select(Asset.id).where(
            Asset.id == asset_id, Asset.trashed_at.is_(None), album_scope(album_id)
        )
    )
    if member is None:
        if await album_service.own_assets(db, lib.library_id, [asset_id]):
            raise api_error(422, "cover_not_in_album", "The cover must be a photo in this album.")
        raise _not_found()
    return (await display_ids(db, lib.library_id, [asset_id]))[asset_id]


@router.get("/albums", response_model=list[AlbumOut])
@reads_only
async def list_albums(lib: Lib, db: Db) -> list[AlbumOut]:
    return await album_service.list_albums(db, lib.library_id)


@router.post("/albums", response_model=AlbumOut, status_code=201)
async def create_album(body: AlbumCreate, lib: Lib, db: Db) -> AlbumOut:
    ids = await _checked_assets(db, lib, body.asset_ids)
    album = await album_service.create(db, lib.library_id, body.name, by=lib.user_id, photos=ids)
    await db.commit()
    return await album_service.album_out(db, lib.library_id, album.id)


@router.get("/albums/{album_id}", response_model=AlbumOut)
async def get_album(album_id: str, lib: Lib, db: Db) -> AlbumOut:
    """The album, for its owner or a recipient (``role``, ``ownerName`` and ``sharedAt`` say
    which)."""
    return await album_view(db, await _access(db, lib, album_id))


@router.patch("/albums/{album_id}", response_model=AlbumOut)
async def update_album(album_id: str, body: AlbumPatch, lib: Lib, db: Db) -> AlbumOut:
    album = await _album(db, lib, album_id)
    values: dict[str, Any] = {}
    if body.name is not None:
        values["name"] = body.name
    if "cover_asset_id" in body.model_fields_set:
        values["cover_asset_id"] = (
            await _checked_cover(db, lib, album.id, body.cover_asset_id)
            if body.cover_asset_id is not None
            else None
        )
    if values:
        values["updated_at"] = func.now()
        await db.execute(update(Album).where(Album.id == album.id).values(**values))
        await db.commit()
    return await album_service.album_out(db, lib.library_id, album.id)


@router.delete("/albums/{album_id}", status_code=204, response_class=Response)
async def delete_album(album_id: str, lib: Lib, db: Db) -> Response:
    """Deletes the album. The photos in it stay in the library."""
    album = await _album(db, lib, album_id)
    await db.delete(album)
    await db.commit()
    return Response(status_code=204)


@router.post("/albums/{album_id}/assets", response_model=Counted)
async def add_to_album(album_id: str, body: AssetIds, lib: Lib, db: Db) -> Counted:
    """Adds assets of the user's library to the album; ``count`` is how many were not in it
    already. The owner, or a contributor of a shared album (their assets stay in their library)."""
    album = (await _contributable(db, lib, album_id)).album
    ids = await _checked_assets(db, lib, body.asset_ids)
    count = await put_in(db, album, ids)
    await db.commit()
    return Counted(count=count)


@router.post("/albums/{album_id}/assets/remove", response_model=Counted)
async def remove_from_album(album_id: str, body: AssetIds, lib: Lib, db: Db) -> Counted:
    """Takes assets out of the album (they stay in their library). The owner may take out any;
    a contributor only assets of their own library (others' ids are skipped)."""
    access = await _contributable(db, lib, album_id)
    count = await take_out(db, lib, access, body.asset_ids)
    await db.commit()
    return Counted(count=count)


class AlbumMove(RequestModel):
    asset_ids: list[uuid.UUID] = Field(min_length=1, max_length=MAX_IDS)
    # The photo to move them in front of; null or absent: to the end.
    before_id: uuid.UUID | None = None


@router.post("/albums/{album_id}/order", response_model=Counted, responses=error_responses(422))
async def reorder_album(album_id: str, body: AlbumMove, lib: Lib, db: Db) -> Counted:
    """Moves photos of the album in front of another (or to the end). The owner or a contributor,
    any photo of the album. Ids not in the album are skipped; ``count`` says how many moved. 409
    ``anchor_gone`` when ``beforeId`` is no longer in the album, 422 ``anchor_moved`` when it is
    one of the moved ones."""
    album = (await _contributable(db, lib, album_id)).album
    if body.before_id is not None and body.before_id in body.asset_ids:
        raise api_error(422, "anchor_moved", "The photo to move in front of is being moved.")
    try:
        await _lock_timeout(db)
        count = await album_order.move(db, album.id, body.asset_ids, body.before_id)
        await db.commit()
    except album_order.AnchorGone:
        await db.rollback()
        raise api_error(409, "anchor_gone", "The album changed. Try again.") from None
    except DBAPIError as exc:
        await db.rollback()
        raise _busy(exc) or exc from None
    return Counted(count=count)
