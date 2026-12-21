"""``GET /api/storage/usage``: the storage meter (OP-031); how it is computed: library/usage.py."""

from fastapi import APIRouter, Depends

from openphotos.api.errors import error_responses
from openphotos.api.keys import require_keys_ready
from openphotos.api.library import Lib
from openphotos.api.schemas import ApiModel
from openphotos.auth.deps import CurrentPrincipal, Db
from openphotos.library import usage
from openphotos.library.usage import ServerUsage, Usage

router = APIRouter(
    tags=["storage"],
    dependencies=[Depends(require_keys_ready)],
    responses=error_responses(401),
)


class UsageOut(ApiModel):
    library: Usage  # the signed-in user's library
    server: ServerUsage | None  # every library on the server; owners and admins only, else null


@router.get("/storage/usage", response_model=UsageOut)
async def storage_usage(lib: Lib, principal: CurrentPrincipal, db: Db) -> UsageOut:
    """Bytes stored for the user's library, split into originals and derivatives (ciphertext
    length in the bucket), the number of photos and videos, and what the trash holds. Owners and
    admins also get the server total."""
    mine = await usage.library_usage(db, lib.library_id)
    server = None
    if principal.user.role in ("owner", "admin"):
        server = await usage.server_usage(db)
    return UsageOut(library=mine, server=server)
