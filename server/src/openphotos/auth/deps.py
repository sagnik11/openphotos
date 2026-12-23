"""FastAPI dependencies: database session, current user, and role checks.

Users sign in through the auth service (``auth/``, Better Auth). These dependencies only read
the session it created; see ``openphotos.auth.session`` for the cookie contract.
"""

import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import timedelta
from typing import Annotated, Any, TypeVar

from fastapi import Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession

from openphotos.api.errors import api_error
from openphotos.api.schemas import Role
from openphotos.auth.session import Principal, cookie_name, load_principal, unsign, utcnow
from openphotos.config import Settings

log = logging.getLogger("openphotos.auth")

Endpoint = TypeVar("Endpoint", bound=Callable[..., Any])


def get_app_settings(request: Request) -> Settings:
    return request.app.state.settings


def reads_only(endpoint: Endpoint) -> Endpoint:
    """Marks a route that writes nothing: its ``Db`` runs every statement on its own
    (``db.session.create_reader``). Goes below the route decorator."""
    endpoint.__dict__["reads_only"] = True
    return endpoint


async def get_db(request: Request) -> AsyncIterator[AsyncSession]:
    """One session per request. Handlers commit explicitly; anything uncommitted rolls back."""
    state = request.app.state
    reads = getattr(request.scope.get("endpoint"), "reads_only", False)
    async with (state.reader if reads else state.sessionmaker)() as session:
        yield session


AppSettings = Annotated[Settings, Depends(get_app_settings)]
Db = Annotated[AsyncSession, Depends(get_db)]


def client_address(request: Request) -> str:
    """The client address as uvicorn resolved it (``forwarded_allow_ips`` decides trust)."""
    return request.client.host if request.client else "unknown"


def _unauthenticated(message: str = "Sign in to continue.") -> Exception:
    return api_error(401, "unauthenticated", message)


async def current_principal(request: Request, db: Db, settings: AppSettings) -> Principal:
    """The signed-in user and their Better Auth session, or 401.

    401 for: no cookie, a cookie whose signature does not verify, an unknown, expired or too old
    session, and a disabled (banned) user.
    """
    raw = request.cookies.get(cookie_name(settings.cookie_secure))
    if not raw:
        raise _unauthenticated()
    if settings.auth_secret is None:
        log.error("BETTER_AUTH_SECRET is not set; every session cookie is refused")
        raise _unauthenticated()
    token = unsign(raw, settings.auth_secret.get_secret_value())
    if token is None:
        raise _unauthenticated("Your session has ended. Sign in again.")
    principal = await load_principal(
        db, token, max_age=timedelta(days=settings.session_max_days), now=utcnow()
    )
    if principal is None:
        raise _unauthenticated("Your session has ended. Sign in again.")
    return principal


CurrentPrincipal = Annotated[Principal, Depends(current_principal)]


def require_role(
    *roles: Role, elevated: bool = True
) -> Callable[[Principal, Settings], Awaitable[Principal]]:
    """Dependency factory: the signed-in user must have one of ``roles``.

    With ``elevated`` (the default), the session must also be younger than
    ``elevated_session_hours`` (12 hours: 03-architecture.md section 7, "12 hours for owner-only
    pages"); an older session gets 403 ``reauth_required`` and the client signs in again, which
    issues a fresh session. The auth service applies the same rule (Better Auth ``freshAge``).
    """
    allowed = frozenset(roles)

    async def dependency(principal: CurrentPrincipal, settings: AppSettings) -> Principal:
        if principal.user.role not in allowed:
            raise api_error(403, "forbidden", "You do not have permission to do this.")
        if elevated:
            age = utcnow() - principal.session.created_at
            if age > timedelta(hours=settings.elevated_session_hours):
                raise api_error(403, "reauth_required", "Sign in again to continue.")
        return principal

    return dependency


OwnerOrAdmin = Annotated[Principal, Depends(require_role("owner", "admin"))]
Owner = Annotated[Principal, Depends(require_role("owner"))]
