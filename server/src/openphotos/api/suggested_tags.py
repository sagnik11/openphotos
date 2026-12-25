"""Suggested tags: words that smart search finds in the caller's own photos
(``openphotos.ml.suggest``; docs/design/search-and-people.md, section 11).

* ``GET /api/assets/{id}/suggested-tags``: a few words for one photo.
* ``GET /api/tags/suggested``: every word that some photos show, with how many.
* ``GET /api/tags/suggested/{word}``: those photos.
* ``POST /api/tags/suggested/{word}``: the caller's answer, the only way a word becomes a tag.
* ``PUT /api/tags/suggested/{word}``: switches a word off or on.

A photo of somebody else has no suggestions, however it was shared. With smart search off, by the
operator or by the owner, there are none at all.
"""

import time
import uuid
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import Field, model_validator
from pydantic_core import PydanticCustomError
from sqlalchemy.exc import DBAPIError

from openphotos.api.errors import api_error, error_responses
from openphotos.api.keys import require_keys_ready
from openphotos.api.library import MAX_IDS, Lib, _busy, _lock_timeout
from openphotos.api.schemas import ApiModel, RequestModel
from openphotos.api.tags import TagName, TagRef, too_many
from openphotos.auth.deps import AppSettings, Db, reads_only
from openphotos.config import Settings
from openphotos.library.tags import TooManyTags
from openphotos.ml import features, manifest, suggest
from openphotos.ml.search import PATIENCE
from openphotos.ml.tag_words import tag_words

router = APIRouter(
    tags=["tags"],
    dependencies=[Depends(require_keys_ready)],
    responses=error_responses(401, 403, 404, 409, 422, 503),
)

Ids = Annotated[list[uuid.UUID], Field(max_length=MAX_IDS)]


class WordOut(ApiModel):
    word: str = Field(description="Its key, which stays the same in every language")
    name: str = Field(description="In English: what a new tag is called unless the client says")
    tag: TagRef | None = Field(description="The tag that the user has for it")


class WordCount(WordOut):
    count: int = Field(description="Photos and videos that show it and do not have the tag")


class SuggestedOut(ApiModel):
    state: Literal["off", "loading", "ready"] = Field(
        description="off: smart search is; loading: ask again in a few seconds"
    )
    items: list[WordCount] = Field(description="The word with the most photos first")
    off: list[WordOut] = Field(description="Words that the user does not want to see")


class PhotosOut(WordCount):
    state: Literal["off", "loading", "ready"]
    asset_ids: list[uuid.UUID] = Field(description="The likeliest first, up to ``limit``")


class ForPhoto(ApiModel):
    items: list[WordOut] = Field(description="At most five, the likeliest first")


class Answer(RequestModel):
    yes: Ids = Field(default_factory=list, description="These get the tag")
    no: Ids = Field(default_factory=list, description="The word is not suggested for them again")
    name: TagName | None = Field(None, description="For the new tag, if there is none for the word")

    @model_validator(mode="after")
    def _one_answer(self) -> "Answer":
        if not self.yes and not self.no:
            raise PydanticCustomError("no_photos", "Send photos in yes, in no, or in both")
        if set(self.yes) & set(self.no):
            raise PydanticCustomError("yes_and_no", "A photo cannot be in yes and in no")
        return self


class Answered(ApiModel):
    count: int = Field(description="Photos that have the tag now, of those in yes")
    tag: TagRef | None


class Switch(RequestModel):
    off: bool


def _word(word: str) -> str:
    if word not in tag_words().words:
        raise api_error(404, "not_found", "No such word.")
    return word


def _out(word: str, tag: suggest.TagName | None) -> dict[str, object]:
    ref = TagRef(id=tag[0], name=tag[1]) if tag else None
    return {"word": word, "name": tag_words().words[word].names[0], "tag": ref}


def _available(settings: Settings) -> bool:
    return features.SEARCH in features.available(settings)


async def _suggested(
    request: Request, lib: Lib, db: Db, settings: Settings
) -> suggest.Suggested | None:
    if not _available(settings):
        return None
    return await suggest.suggested(
        db,
        index=request.app.state.vector_index,
        keyring=request.app.state.keyring,
        library_id=lib.library_id,
        model=manifest.model(features.SEARCH.name),
        deadline=time.monotonic() + PATIENCE,
    )


@router.get("/tags/suggested", response_model=SuggestedOut)
@reads_only
async def list_suggested(
    request: Request, lib: Lib, db: Db, settings: AppSettings, response: Response
) -> SuggestedOut:
    """While ``state`` is ``loading`` the counts are of the photos that are in memory so far."""
    response.headers["Cache-Control"] = "private, no-store"
    found = await _suggested(request, lib, db, settings)
    if found is None:
        return SuggestedOut(state="off", items=[], off=[])
    counts = sorted(((len(ids), word) for word, ids in found.photos.items()), key=lambda c: -c[0])
    return SuggestedOut(
        state="ready" if found.complete else "loading",
        items=[
            WordCount.model_validate({**_out(word, found.known.tag(word)), "count": count})
            for count, word in counts
        ],
        off=[
            WordOut.model_validate(_out(word, found.known.tag(word)))
            for word in found.words.keys
            if word in found.known.off
        ],
    )


@router.get("/tags/suggested/{word}", response_model=PhotosOut)
@reads_only
async def suggested_photos(
    word: str,
    request: Request,
    lib: Lib,
    db: Db,
    settings: AppSettings,
    response: Response,
    limit: Annotated[int, Query(ge=1, le=MAX_IDS)] = 200,
) -> PhotosOut:
    """None for a word that is switched off. The rows come from ``POST /api/assets/rows``."""
    response.headers["Cache-Control"] = "private, no-store"
    _word(word)
    found = await _suggested(request, lib, db, settings)
    if found is None:
        return PhotosOut.model_validate(
            {**_out(word, None), "state": "off", "count": 0, "asset_ids": []}
        )
    return PhotosOut.model_validate(
        {
            **_out(word, found.known.tag(word)),
            "state": "ready" if found.complete else "loading",
            "count": len(found.photos.get(word, ())),
            "asset_ids": found.of(word, limit),
        }
    )


@router.post("/tags/suggested/{word}", response_model=Answered)
async def answer_suggestion(word: str, body: Answer, lib: Lib, db: Db) -> Answered:
    """Photos of others, and photos in the trash, are skipped."""
    _word(word)
    await _lock_timeout(db)
    try:
        count, tag = await suggest.answer(
            db, lib.library_id, word, name=body.name, yes=body.yes, no=body.no
        )
        await db.commit()
    except TooManyTags:
        await db.rollback()
        raise too_many() from None
    except DBAPIError as exc:
        await db.rollback()
        busy: HTTPException | None = _busy(exc)
        raise busy or exc from None
    return Answered(count=count, tag=TagRef(id=tag[0], name=tag[1]) if tag else None)


@router.put("/tags/suggested/{word}", status_code=204, response_class=Response)
async def switch_word(word: str, body: Switch, lib: Lib, db: Db) -> Response:
    """A word that is off is suggested for no photo. Tags stay as they are."""
    await suggest.switch(db, lib.library_id, _word(word), off=body.off)
    await db.commit()
    return Response(status_code=204)


@router.get("/assets/{asset_id}/suggested-tags", response_model=ForPhoto)
@reads_only
async def suggested_for_photo(
    asset_id: uuid.UUID,
    request: Request,
    lib: Lib,
    db: Db,
    settings: AppSettings,
    response: Response,
) -> ForPhoto:
    """Empty for a photo that is not the caller's, that is in the trash or that nobody has looked
    at yet: the answer does not say which."""
    response.headers["Cache-Control"] = "private, no-store"
    if not _available(settings):
        return ForPhoto(items=[])
    found = await suggest.of_photo(
        db,
        keyring=request.app.state.keyring,
        library_id=lib.library_id,
        asset_id=asset_id,
        model=manifest.model(features.SEARCH.name),
    )
    return ForPhoto(items=[WordOut.model_validate(_out(word, tag)) for word, tag in found])
