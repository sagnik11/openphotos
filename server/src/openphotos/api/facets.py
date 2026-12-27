"""``POST /api/facets`` (OP-036): counts per facet value for the current filter.

The body is the shared filter (``openphotos.api.filters``); the answer is
``openphotos.library.facets.FacetCounts`` plus ``total``. Each facet's counts leave that facet's
own selection out, so a control can show what choosing another value would give. Details and the
numbers it must meet are in server/README.md, "Filters and facets".
"""

from fastapi import APIRouter, Depends

from openphotos.api.compress import compressed
from openphotos.api.errors import error_responses
from openphotos.api.filters import FilterBody, prepare_filter
from openphotos.api.keys import require_keys_ready
from openphotos.api.library import Lib
from openphotos.api.places import Places
from openphotos.api.schemas import ApiModel
from openphotos.auth.deps import Db, reads_only
from openphotos.library.facets import FacetCounts, facet_counts

router = APIRouter(
    tags=["facets"],
    dependencies=[Depends(require_keys_ready)],
    responses=error_responses(401, 403, 404, 409),
)


class FacetsOut(ApiModel):
    total: int  # items the whole filter matches
    facets: FacetCounts
    sync_token: str


@router.post("/facets", response_model=FacetsOut)
@reads_only
@compressed
async def facets(body: FilterBody, lib: Lib, db: Db, gazetteer: Places) -> FacetsOut:
    """Counts for every facet value, each against the filter minus that facet (AND across
    facets, OR within one). Includes the year and month histogram for the scrubber."""
    flt = await prepare_filter(
        db, lib.user_id, lib.library_id, body.to_filter(), others=lib.others, people=lib.people
    )
    result = await facet_counts(db, lib.library_id, lib.user_id, flt, gazetteer)
    return FacetsOut(total=result.total, facets=result.counts, sync_token=str(result.sync_token))
