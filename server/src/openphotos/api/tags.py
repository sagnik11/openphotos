"""Tags: the caller's own words for their own photos (``openphotos.library.tags``).

* ``GET /api/tags``: all of them, with counts.
* ``POST /api/tags/apply``: adds and removes tags on some photos.
* ``POST /api/tags/selection``: which tags some photos have.
* ``PATCH``, ``DELETE /api/tags/{id}``: rename or merge, and delete.
* ``GET /api/assets/{id}/tags``: the tags of one photo.

A tag of somebody else answers 404, like one that does not exist, and a photo somebody shared with
the caller shows no tags. Finding photos by tag goes through the shared filter (``tagIds``).
"""

import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import AfterValidator, Field, StringConstraints
from pydantic_core import PydanticCustomError
from sqlalchemy.exc import DBAPIError, IntegrityError

from openphotos.api.errors import api_error, error_responses
from openphotos.api.keys import require_keys_ready
from openphotos.api.library import MAX_IDS, Lib, _busy, _lock_timeout
from openphotos.api.schemas import ApiModel, RequestModel
from openphotos.auth.deps import Db, reads_only
from openphotos.library import tags as service
from openphotos.library.albums import owned_assets
from openphotos.library.tags import MAX_NAME, MAX_TAGS, Counted, Missing, NameTaken, TooManyTags
from openphotos.media import access
from openphotos.ml import suggest

router = APIRouter(
    tags=["tags"],
    dependencies=[Depends(require_keys_ready)],
    responses=error_responses(401, 403, 404, 409, 422, 503),
)

MAX_AT_ONCE = 100  # tags added or removed by one request


def _clean(value: str) -> str:
    name = service.clean(value)
    if not name:
        raise PydanticCustomError("empty_name", "A tag needs a name")
    if len(name) > MAX_NAME:  # a few signs are longer in the form that is kept
        raise PydanticCustomError("string_too_long", "The name of a tag is too long")
    return name


TagName = Annotated[str, StringConstraints(max_length=MAX_NAME), AfterValidator(_clean)]


class TagRef(ApiModel):
    id: uuid.UUID
    name: str


class TagOut(TagRef):
    count: int = Field(description="Photos and videos with the tag, without those in the trash")


class TagsOut(ApiModel):
    items: list[TagOut]


class Apply(RequestModel):
    asset_ids: list[uuid.UUID] = Field(min_length=1, max_length=MAX_IDS)
    add: list[TagName] = Field(
        default_factory=list, max_length=MAX_AT_ONCE, description="Names. A new one makes a tag"
    )
    remove: list[uuid.UUID] = Field(
        default_factory=list, max_length=MAX_AT_ONCE, description="Ids of tags"
    )


class Applied(ApiModel):
    count: int = Field(description="Photos this was about: the caller's own, not in the trash")
    added: list[TagRef]


class Selection(RequestModel):
    asset_ids: list[uuid.UUID] = Field(min_length=1, max_length=MAX_IDS)


class SelectionOut(ApiModel):
    photos: int = Field(description="How many of them are the caller's own")
    items: list[TagOut]


class TagPatch(RequestModel):
    name: TagName
    merge: bool = Field(default=False, description="If another tag has the name, become that one")


class PhotoTags(ApiModel):
    items: list[TagRef]


def _missing(what: str = "tag") -> HTTPException:
    return api_error(404, "not_found", f"No such {what}.")


def too_many() -> HTTPException:
    return api_error(409, "too_many_tags", f"A library has at most {MAX_TAGS} different tags.")


def _out(tags: list[Counted]) -> list[TagOut]:
    return [TagOut(id=t.id, name=t.name, count=t.count) for t in tags]


@router.get("/tags", response_model=TagsOut)
@reads_only
async def list_tags(lib: Lib, db: Db) -> TagsOut:
    """By name. A tag that is on no photo stays until it is deleted."""
    return TagsOut(items=_out(await service.all_tags(db, lib.library_id)))


@router.post("/tags/apply", response_model=Applied)
async def apply_tags(body: Apply, lib: Lib, db: Db) -> Applied:
    """Photos of others, and photos in the trash, are skipped. A tag that is taken off a photo is
    not suggested for it again."""
    await _lock_timeout(db)
    try:
        count, added = await service.apply(
            db, lib.library_id, body.asset_ids, add=body.add, remove=body.remove
        )
        if body.remove:
            await suggest.taken_off(db, lib.library_id, body.asset_ids, body.remove)
        await db.commit()
    except TooManyTags:
        await db.rollback()
        raise too_many() from None
    except DBAPIError as exc:
        await db.rollback()
        raise _busy(exc) or exc from None
    return Applied(count=count, added=[TagRef(id=i, name=name) for i, name in added])


@router.post("/tags/selection", response_model=SelectionOut)
@reads_only
async def tags_of_selection(body: Selection, lib: Lib, db: Db) -> SelectionOut:
    photos, tags = await service.of_selection(db, lib.library_id, body.asset_ids)
    return SelectionOut(photos=photos, items=_out(tags))


@router.patch("/tags/{tag_id}", response_model=TagRef)
async def rename_tag(tag_id: uuid.UUID, body: TagPatch, lib: Lib, db: Db) -> TagRef:
    """409 ``name_taken`` (with ``tagId``) if another tag has the name, unless ``merge`` is set:
    then that tag gets the photos, and smart albums follow. Answers the tag that is left."""
    for last in (False, True):
        await _lock_timeout(db)
        try:
            left, name = await service.rename(
                db, lib.library_id, tag_id, body.name, merge=body.merge
            )
            await db.commit()
            return TagRef(id=left, name=name)
        except Missing:
            raise _missing() from None
        except NameTaken as exc:
            error = api_error(409, "name_taken", "Another tag has this name.")
            error.detail = {**dict[str, Any](error.detail), "tagId": str(exc.tag_id)}  # type: ignore[arg-type]
            raise error from None
        except IntegrityError:  # somebody made a tag with this name at this moment
            await db.rollback()
            if last:
                raise
        except DBAPIError as exc:
            await db.rollback()
            raise _busy(exc) or exc from None
    raise AssertionError("not reached")


@router.delete("/tags/{tag_id}", status_code=204, response_class=Response)
async def delete_tag(tag_id: uuid.UUID, lib: Lib, db: Db) -> Response:
    """Takes the tag from every photo. No photo is touched otherwise."""
    if not await service.remove(db, lib.library_id, tag_id):
        raise _missing()
    await db.commit()
    return Response(status_code=204)


@router.get("/assets/{asset_id}/tags", response_model=PhotoTags)
@reads_only
async def tags_of_photo(asset_id: uuid.UUID, lib: Lib, db: Db) -> PhotoTags:
    """Always empty for a photo somebody shared with the caller."""
    if not await owned_assets(db, lib.library_id, [asset_id]):
        if await access.readable_asset(db, lib.user_id, asset_id) is None:
            raise _missing("photo")
        return PhotoTags(items=[])
    tags = (await service.of_photos(db, lib.library_id, [asset_id])).get(asset_id, [])
    return PhotoTags(items=[TagRef(id=i, name=name) for i, name in tags])
