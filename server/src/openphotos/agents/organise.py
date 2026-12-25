"""The tools that change something: albums, favorites and tags. They need the permission Organise.

What they do can be undone in the app, and an answer names every photo that is different now. None
of them deletes an album, a tag or a photo, gives anything another name, or shares.

They work on the person's own photos, and on albums as far as the person may change them in the app,
with the functions behind its routes. Two things are stricter here than there, because the one who
asks is a model that somebody's text may have misled:

* An album that others see changes only when the call says that this is known
  (``shared_with_others_ok``): a photo that is put there is shown to them.
* A second album with the same name is not made. It is mostly the same request sent twice.
"""

import uuid
from collections.abc import AsyncIterator, Collection, Sequence
from contextlib import asynccontextmanager, suppress
from typing import Annotated, Any

from pydantic import Field
from sqlalchemy import func, select
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from openphotos.agents.look import PhotoId, album_facts, photo_id
from openphotos.agents.registry import (
    CHANGES,
    ORGANISE,
    Args,
    Context,
    Result,
    ToolError,
    tool,
)
from openphotos.api.library import AlbumName, _busy, _lock_timeout, put_in, take_out
from openphotos.api.tags import TagName
from openphotos.db.models import Album, AlbumShare, Asset
from openphotos.library import albums, tags
from openphotos.library.favorites import set_favorites
from openphotos.library.pairs import display_ids, in_album
from openphotos.library.tags import MAX_TAGS, TooManyTags
from openphotos.ml import suggest
from openphotos.sharing.access import AlbumAccess, album_access
from openphotos.sharing.views import album_view

MAX_PHOTOS = 200
MAX_TAGS_AT_ONCE = 20

PhotoIds = Annotated[
    list[PhotoId],
    Field(
        min_length=1,
        max_length=MAX_PHOTOS,
        description=f"Ids as search_photos returns them, {MAX_PHOTOS} at most",
    ),
]
TagNames = Annotated[list[TagName], Field(min_length=1, max_length=MAX_TAGS_AT_ONCE)]
OthersOk = Annotated[
    bool,
    Field(
        description="Only for an album that other people see: true when the person has been told "
        "so and wants the change"
    ),
]
NOT_THEIRS = "not a photo of this person's own, or in the trash"


@asynccontextmanager
async def _changing(ctx: Context) -> AsyncIterator[AsyncSession]:
    """A session that writes. ``ctx.db`` gives its connection back first (``look._at_once``)."""
    await ctx.db.rollback()
    async with ctx.writer() as db:
        try:
            await _lock_timeout(db)
            yield db
        except DBAPIError as exc:
            await db.rollback()
            raise _busy(exc) or exc from None


def _ids(values: Sequence[str]) -> list[uuid.UUID]:
    return list(dict.fromkeys(photo_id(v) for v in values))


def _texts(ids: Sequence[uuid.UUID]) -> list[str]:
    return [str(i) for i in ids]


def _skipped(wanted: Sequence[uuid.UUID], done: Collection[uuid.UUID], why: str) -> dict[str, Any]:
    left = [i for i in wanted if i not in done]
    return {"skipped": {"ids": _texts(left), "why": why}} if left else {}


def _changed(photos: Sequence[uuid.UUID], changed: Collection[uuid.UUID]) -> dict[str, Any]:
    return {
        "changed": _texts([i for i in photos if i in changed]),
        "already_so": len(photos) - len(changed),
    }


async def _own(
    db: AsyncSession, ctx: Context, wanted: Sequence[uuid.UUID]
) -> tuple[list[uuid.UUID], dict[str, Any]]:
    """The person's own among these photos, as the library shows them, and what the answer says
    about the rest: the same for somebody else's photo and for one that does not exist."""
    library_id = ctx.lib.library_id
    owned = await albums.owned_assets(db, library_id, wanted)
    if wanted and not owned:
        raise ToolError(f"Nothing was changed. Each of these is {NOT_THEIRS}.")
    shown = await display_ids(db, library_id, [i for i in wanted if i in owned])
    return list(dict.fromkeys(shown.values())), _skipped(wanted, owned, NOT_THEIRS)


# --- Albums -----------------------------------------------------------------------------------


async def _album(db: AsyncSession, ctx: Context, raw: str) -> AlbumAccess:
    found = None
    with suppress(ValueError):  # no id at all
        found = await album_access(db, ctx.lib.user_id, ctx.lib.library_id, uuid.UUID(raw))
    if found is None:
        raise ToolError(
            "There is no album with this id that this person can use. Use an id as list_albums "
            "returns it."
        )
    if not found.can_contribute:
        raise ToolError("This album is shared with the person to look at only.")
    return found


async def _others(db: AsyncSession, access: AlbumAccess, ok: bool) -> dict[str, Any]:
    """Who else sees the album, for the answer. Without ``ok`` it is a refusal that says it."""
    if access.is_owner:
        count = (
            select(func.count(), func.count().filter(AlbumShare.include_location))
            .select_from(AlbumShare)
            .where(AlbumShare.album_id == access.album.id)
        )
        people, with_location = (await db.execute(count)).tuples().one()
        if not people:
            return {}
        who = f"This album is shared with {people} {'person' if people == 1 else 'people'}"
        if with_location:
            who += f", {with_location} of them with the locations of the photos"
    else:
        # The app does not tell a guest how many others there are.
        who = "This album belongs to somebody else, who sees it, like everybody it is shared with"
        if access.share is not None and access.share.own_location:
            who += ", with the locations of this person's photos"
    if not ok:
        raise ToolError(
            f"Nothing was changed. {who}. They would see the change, and every photo that is put "
            "into it. Tell the person, and only if they want that, call again with "
            "shared_with_others_ok."
        )
    return {"seen_by_others": f"{who}. They see this change."}


class CreateAlbum(Args):
    name: AlbumName
    photo_ids: Annotated[
        list[PhotoId],
        Field(max_length=MAX_PHOTOS, description="Photos of the person's own to put into it"),
    ] = []


@tool(
    "create_album",
    title="Create an album",
    permission=ORGANISE,
    limit=CHANGES,
    args=CreateAlbum,
    description="""Makes a new album in the person's library, with up to 200 of their own photos if
    you name them. Nobody else sees it: sharing is done by the person in OpenPhotos. Returns the
    album with its id and link, and which photos were skipped.""",
)
async def create_album(ctx: Context, args: CreateAlbum) -> Result:
    wanted, library_id = _ids(args.photo_ids), ctx.lib.library_id
    async with _changing(ctx) as db:
        there = await db.scalar(
            select(Album.id)
            .where(Album.library_id == library_id, func.lower(Album.name) == func.lower(args.name))
            .limit(1)
        )
        if there is not None:
            raise ToolError(
                f"Nothing was changed. An album with this name is there already: {there}. Put the "
                "photos into that one, or choose another name."
            )
        photos, skipped = await _own(db, ctx, wanted)
        album = await albums.create(db, library_id, args.name, by=ctx.lib.user_id, photos=photos)
        await db.commit()
        out = await albums.album_out(db, library_id, album.id)
    return Result({"created": album_facts(ctx, out), **skipped})


class ChangeAlbum(Args):
    album_id: Annotated[PhotoId, Field(description="As list_albums returns it")]
    photo_ids: PhotoIds
    shared_with_others_ok: OthersOk = False


@tool(
    "add_to_album",
    title="Add photos to an album",
    permission=ORGANISE,
    limit=CHANGES,
    args=ChangeAlbum,
    description="""Puts up to 200 of the person's own photos into an album of theirs, or into one
    that is shared with them for adding. If other people see the album, this shows them the photos:
    it is refused until the person has agreed and shared_with_others_ok is set. Returns which photos
    were added, how many were there already and which were skipped.""",
)
async def add_to_album(ctx: Context, args: ChangeAlbum) -> Result:
    wanted = _ids(args.photo_ids)
    async with _changing(ctx) as db:
        access = await _album(db, ctx, args.album_id)
        others = await _others(db, access, args.shared_with_others_ok)
        photos, skipped = await _own(db, ctx, wanted)
        there = set(
            await db.scalars(
                select(Asset.id).where(Asset.id.in_(photos), in_album(access.album.id))
            )
        )
        new = [i for i in photos if i not in there]
        await put_in(db, access.album, new)
        await db.commit()
        out = await album_view(db, access)
    return Result(
        {
            "album": album_facts(ctx, out),
            "added": _texts(new),
            "already_there": len(there),
            **others,
            **skipped,
        }
    )


@tool(
    "remove_from_album",
    title="Take photos out of an album",
    permission=ORGANISE,
    limit=CHANGES,
    args=ChangeAlbum,
    destroys=True,
    description="""Takes up to 200 photos out of an album. The photos stay in the library, and the
    album stays, even if it is empty then. From an album of somebody else only the person's own
    photos can be taken out. If other people see the album it is refused until the person has agreed
    and shared_with_others_ok is set. Returns which photos were taken out.""",
)
async def remove_from_album(ctx: Context, args: ChangeAlbum) -> Result:
    wanted = _ids(args.photo_ids)
    async with _changing(ctx) as db:
        access = await _album(db, ctx, args.album_id)
        others = await _others(db, access, args.shared_with_others_ok)
        there = select(Asset.id).where(
            Asset.id.in_(wanted), Asset.trashed_at.is_(None), in_album(access.album.id)
        )
        if not access.is_owner:
            there = there.where(Asset.library_id == ctx.lib.library_id)
        found = set(await db.scalars(there))
        why = "not in this album" if access.is_owner else f"not in this album, or {NOT_THEIRS}"
        if not found:
            raise ToolError(f"Nothing was changed. Each of these photos is {why}.")
        await take_out(db, ctx.lib, access, list(found))
        await db.commit()
        out = await album_view(db, access)
    return Result(
        {
            "album": album_facts(ctx, out),
            "taken_out": _texts([i for i in wanted if i in found]),
            **others,
            **_skipped(wanted, found, why),
        }
    )


# --- Favorites and tags -------------------------------------------------------------------------


class SetFavorite(Args):
    photo_ids: PhotoIds
    favorite: Annotated[bool, Field(description="false takes the mark away")]


@tool(
    "set_favorite",
    title="Mark favorites",
    permission=ORGANISE,
    limit=CHANGES,
    args=SetFavorite,
    description="""Marks up to 200 of the person's own photos as favorites, or takes the mark away.
    Returns which photos are different now: send those to undo it.""",
)
async def set_favorite(ctx: Context, args: SetFavorite) -> Result:
    async with _changing(ctx) as db:
        photos, skipped = await _own(db, ctx, _ids(args.photo_ids))
        changed = await set_favorites(db, ctx.lib.library_id, photos, args.favorite)
        await db.commit()
    return Result({"favorite": args.favorite, **_changed(photos, changed), **skipped})


class ChangeTags(Args):
    photo_ids: PhotoIds
    tags: TagNames


@tool(
    "add_tags",
    title="Add tags",
    permission=ORGANISE,
    limit=CHANGES,
    args=ChangeTags,
    description="""Puts tags on up to 200 of the person's own photos. A tag that the library does
    not have yet is made, so look at the tags in library_overview first and use those where they
    fit. Only the person sees tags. Returns which tags are new, and which photos did not have all of
    them before.""",
)
async def add_tags(ctx: Context, args: ChangeTags) -> Result:
    library_id = ctx.lib.library_id
    async with _changing(ctx) as db:
        photos, skipped = await _own(db, ctx, _ids(args.photo_ids))
        known = {i for i, _ in (await tags.find(db, library_id, args.tags)).values()}
        before = await tags.of_photos(db, library_id, photos)
        try:
            _, added = await tags.apply(db, library_id, photos, add=args.tags, remove=[])
        except TooManyTags:
            raise ToolError(
                f"Nothing was changed. A library has at most {MAX_TAGS} different tags."
            ) from None
        await db.commit()
    wanted = {i for i, _ in added}
    changed = {p for p in photos if wanted - {i for i, _ in before.get(p, [])}}
    return Result(
        {
            "tags": [name for _, name in added],
            "new_tags": [name for i, name in added if i not in known],
            **_changed(photos, changed),
            **skipped,
        }
    )


@tool(
    "remove_tags",
    title="Remove tags",
    permission=ORGANISE,
    limit=CHANGES,
    args=ChangeTags,
    destroys=True,
    description="""Takes tags off up to 200 of the person's own photos. The tags themselves stay in
    the library. Returns which photos had one of them.""",
)
async def remove_tags(ctx: Context, args: ChangeTags) -> Result:
    library_id = ctx.lib.library_id
    async with _changing(ctx) as db:
        photos, skipped = await _own(db, ctx, _ids(args.photo_ids))
        known = await tags.find(db, library_id, args.tags)
        unknown = [name for name in args.tags if name not in known]
        if unknown:
            raise ToolError(
                f"Nothing was changed. The library has no tag {', '.join(map(repr, unknown))}. "
                "search_photos and library_overview return the tags there are."
            )
        gone = {i: name for i, name in known.values()}
        before = await tags.of_photos(db, library_id, photos)
        changed = {p for p in photos if gone.keys() & {i for i, _ in before.get(p, [])}}
        await tags.apply(db, library_id, photos, add=[], remove=list(gone))
        # As in the app: their words are not suggested for these photos again.
        await suggest.taken_off(db, library_id, list(changed), list(gone))
        await db.commit()
    return Result({"tags": list(gone.values()), **_changed(photos, changed), **skipped})
