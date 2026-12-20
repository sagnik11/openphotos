"""FastAPI dependencies: database session, current user, and role checks."""

from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass
from datetime import timedelta
from typing import Annotated

from fastapi import Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession

from openphotos.api.errors import api_error
from openphotos.api.schemas import Role
from openphotos.auth.cookies import read_session_cookie
from openphotos.auth.sessions import load_session, touch, utcnow
from openphotos.config import Settings
from openphotos.db.models import Session as AuthSession
from openphotos.db.models import User


def get_app_settings(request: Request) -> Settings:
    return request.app.state.settings


async def get_db(request: Request) -> AsyncIterator[AsyncSession]:
    """One session per request. Handlers commit explicitly; anything uncommitted rolls back."""
    async with request.app.state.sessionmaker() as session:
        yield session


AppSettings = Annotated[Settings, Depends(get_app_settings)]
Db = Annotated[AsyncSession, Depends(get_db)]


def client_address(request: Request) -> str:
    """The client address as uvicorn resolved it (``forwarded_allow_ips`` decides trust)."""
    return request.client.host if request.client else "unknown"


def user_agent(request: Request) -> str | None:
    return request.headers.get("user-agent")


@dataclass
class Principal:
    user: User
    session: AuthSession


async def current_principal(request: Request, db: Db, settings: AppSettings) -> Principal:
    token = read_session_cookie(request, settings)
    if not token:
        raise api_error(401, "unauthenticated", "Sign in to continue.")
    now = utcnow()
    found = await load_session(db, token, settings, now)
    if found is None:
        raise api_error(401, "unauthenticated", "Your session has ended. Sign in again.")
    session, user = found
    if touch(session, settings, now):
        await db.commit()
    return Principal(user=user, session=session)


CurrentPrincipal = Annotated[Principal, Depends(current_principal)]


def require_role(
    *roles: Role, elevated: bool = True
) -> Callable[[Principal, Settings], Awaitable[Principal]]:
    """Dependency factory: the signed-in user must have one of ``roles``.

    With ``elevated`` (the default), the session must also be younger than
    ``elevated_session_hours`` (12 hours: 03-architecture.md section 7, "12 hours for owner-only
    pages"); an older session gets 403 ``reauth_required`` and the client asks for the password
    again, which issues a fresh session.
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
