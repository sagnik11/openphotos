"""``POST /api/search``: photos by what they show, or like another photo
(docs/design/search-and-people.md, section 7.2).

It finds what a listing with the same filter would show, in another order, and nothing else. Words
written in a photo are found in the caller's own photos only.

The text is in the body, so that it is in no address and no access log, and it is not kept.
"""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Request
from pydantic import Field, StringConstraints, model_validator
from pydantic_core import PydanticCustomError

from openphotos.api.compress import compressed
from openphotos.api.errors import api_error, error_responses
from openphotos.api.filters import FilterBody, prepare_filter
from openphotos.api.keys import get_store, require_keys_ready
from openphotos.api.library import Lib
from openphotos.api.schemas import ApiModel, RequestModel
from openphotos.auth.deps import AppSettings, CurrentPrincipal, Db, reads_only
from openphotos.library.rows import AssetRow
from openphotos.ml import features, manifest
from openphotos.ml import search as service
from openphotos.ml.search import Match
from openphotos.uploads.runtime import RateLimiter

PER_MINUTE = 60  # for each user
MAX_RESULTS = 500


async def rate_limit_search(request: Request, principal: CurrentPrincipal) -> None:
    limiter: RateLimiter = request.app.state.search_limiter
    wait = limiter.take("search", principal.user.id, PER_MINUTE)
    if wait > 0:
        raise api_error(
            429,
            "rate_limited",
            "Too many searches; slow down.",
            headers={"Retry-After": str(max(1, round(wait)))},
        )


router = APIRouter(
    tags=["smart search and people"],
    dependencies=[Depends(require_keys_ready)],
    responses=error_responses(401, 403, 404, 409, 429),
)

SearchText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]


class SearchIn(RequestModel):
    text: SearchText | None = None
    similar_to: uuid.UUID | None = None
    filter: FilterBody = Field(default_factory=FilterBody)
    limit: int = Field(default=200, ge=1, le=MAX_RESULTS)

    @model_validator(mode="after")
    def _one(self) -> "SearchIn":
        if (self.text is None) == (self.similar_to is None):
            raise PydanticCustomError("text_or_similar", "Send either text or similarTo")
        return self


class SearchHit(ApiModel):
    asset: AssetRow
    match: Match


class SearchOut(ApiModel):
    items: list[SearchHit]  # matches of the name, strong ones, text in the photo, weak ones
    indexed: int  # of what a listing without the filter shows, or of its albums
    total: int
    ready: bool = Field(description="False: only names were compared, or not all photos yet")


@router.post("/search", response_model=SearchOut, dependencies=[Depends(rate_limit_search)])
@reads_only
@compressed
async def search(
    body: SearchIn, request: Request, lib: Lib, db: Db, settings: AppSettings
) -> SearchOut:
    here = features.available(settings)
    if features.SEARCH not in here and features.TEXT not in here:
        raise api_error(404, "search_off", "This server does not have this feature.")
    flt = await prepare_filter(
        db,
        lib.user_id,
        lib.library_id,
        body.filter.to_filter(),
        others=lib.others,
        people=lib.people,
    )
    answer = await service.search(
        db,
        index=request.app.state.vector_index,
        texts=request.app.state.text_index if features.TEXT in here else None,
        keyring=request.app.state.keyring,
        store=await get_store(request, db),
        model=manifest.model(features.SEARCH.name) if features.SEARCH in here else None,
        user_id=lib.user_id,
        library_id=lib.library_id,
        flt=flt,
        text=body.text,
        similar_to=body.similar_to,
        limit=body.limit,
    )
    if answer is None:
        raise api_error(404, "search_off", "Smart search is switched off.")
    if answer == "no such photo":
        raise api_error(404, "not_found", "No such photo.")
    return SearchOut(
        items=[SearchHit(asset=h.asset, match=h.match) for h in answer.hits],
        indexed=answer.indexed,
        total=answer.total,
        ready=answer.ready,
    )
