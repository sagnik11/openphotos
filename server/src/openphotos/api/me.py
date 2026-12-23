"""/api/me: the signed-in user and their library (created on first use, with its key)."""

from fastapi import APIRouter, Request

from openphotos.api.errors import api_error, error_responses
from openphotos.api.schemas import Me, as_role
from openphotos.auth.deps import CurrentPrincipal, Db
from openphotos.auth.library import ensure_library
from openphotos.keys.errors import KeyLifecycleError

router = APIRouter(tags=["me"], responses=error_responses(401))


@router.get("/me", responses=error_responses(503))
async def me(principal: CurrentPrincipal, db: Db, request: Request) -> Me:
    user = principal.user
    # Read before ensure_library: it may end the transaction, which expires ORM objects.
    user_id, email, display_name = user.id, user.email, user.display_name
    role, created_at = as_role(user.role), user.created_at
    try:
        library_id = principal.library_id or await ensure_library(
            db, request.app.state.keyring, user_id=user_id, display_name=display_name
        )
    except KeyLifecycleError as exc:
        raise api_error(503, exc.code, exc.message) from None
    return Me(
        id=user_id,
        email=email,
        display_name=display_name,
        role=role,
        library_id=library_id,
        created_at=created_at,
    )
