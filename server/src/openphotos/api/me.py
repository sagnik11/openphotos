"""/api/me: the signed-in user and their library (created on first use, with its key)."""

from fastapi import APIRouter

from openphotos.api.errors import error_responses
from openphotos.api.library import Lib
from openphotos.api.schemas import Me, as_role
from openphotos.auth.deps import CurrentPrincipal, reads_only

router = APIRouter(tags=["me"], responses=error_responses(401))


@router.get("/me", responses=error_responses(503))
@reads_only
async def me(principal: CurrentPrincipal, lib: Lib) -> Me:
    user = principal.user
    return Me(
        id=user.id,
        email=user.email,
        display_name=user.display_name,
        role=as_role(user.role),
        library_id=lib.library_id,
        created_at=user.created_at,
    )
