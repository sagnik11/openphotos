"""/api/users: user management for owners and admins.

Owners can do everything here. Admins can list users and manage invites for new members, but
cannot invite owners or admins, change roles, disable users or issue reset links. Members can
use none of it. Every route needs a session younger than ``elevated_session_hours``.
"""

import uuid
from datetime import timedelta

from fastapi import APIRouter, Depends, Request, Response
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from openphotos.api.auth import no_store
from openphotos.api.errors import api_error, error_responses
from openphotos.api.schemas import (
    InviteCreateRequest,
    LinkCreated,
    PendingLink,
    RoleChangeRequest,
    UserInfo,
    as_purpose,
    as_role,
)
from openphotos.auth.accounts import delete_pending_resets, link_url, new_link
from openphotos.auth.audit import audit
from openphotos.auth.deps import AppSettings, Db, Owner, OwnerOrAdmin, Principal, client_address
from openphotos.auth.sessions import revoke_user_sessions, utcnow
from openphotos.db.models import Invite, User

_RANK = {"member": 0, "admin": 1, "owner": 2}

router = APIRouter(
    prefix="/users",
    tags=["users"],
    dependencies=[Depends(no_store)],
    responses=error_responses(400, 401, 403, 404),
)


def _user_info(user: User) -> UserInfo:
    return UserInfo(
        id=user.id,
        email=user.email,
        display_name=user.display_name,
        role=as_role(user.role),
        created_at=user.created_at,
        disabled_at=user.disabled_at,
    )


def _link_created(row: Invite, token: str, link: str) -> LinkCreated:
    return LinkCreated(
        id=row.id,
        purpose=as_purpose(row.purpose),
        role=as_role(row.role),
        token=token,
        link=link,
        expires_at=row.expires_at,
    )


async def _other_user(db: AsyncSession, principal: Principal, user_id: uuid.UUID) -> User:
    """The target of an owner action: must exist and must not be the acting owner.

    Locks the rows of all active owners first and re-checks that the actor is still one of
    them. Owner actions are therefore serialized, so two owners demoting or disabling each other
    at the same moment cannot leave the instance without an owner: the second one finds it is no
    longer an owner and gets 403.
    """
    if user_id == principal.user.id:
        raise api_error(400, "cannot_change_self", "You cannot do this to your own account here.")
    owners = await db.scalars(
        select(User.id)
        .where(User.role == "owner", User.disabled_at.is_(None))
        .order_by(User.id)
        .with_for_update()
    )
    if principal.user.id not in set(owners):
        raise api_error(403, "forbidden", "You do not have permission to do this.")
    user = await db.get(User, user_id)
    if user is None:
        raise api_error(404, "user_not_found", "No such user.")
    return user


async def _void_links_created_by(db: AsyncSession, user_id: uuid.UUID) -> None:
    """Unused invites a user created stop working when they lose the right to create them."""
    await db.execute(delete(Invite).where(Invite.created_by == user_id, Invite.used_at.is_(None)))


@router.get("")
async def list_users(_: OwnerOrAdmin, db: Db) -> list[UserInfo]:
    users = await db.scalars(select(User).order_by(User.created_at))
    return [_user_info(u) for u in users]


# --- Invites ----------------------------------------------------------------------------------


@router.post("/invites", status_code=201)
async def create_invite(
    body: InviteCreateRequest,
    request: Request,
    principal: OwnerOrAdmin,
    db: Db,
    settings: AppSettings,
) -> LinkCreated:
    """Create a single-use invite link. The token is returned once; only its hash is stored."""
    if principal.user.role != "owner" and body.role != "member":
        raise api_error(403, "forbidden", "Only an owner can invite owners and admins.")
    now = utcnow()
    token, row = new_link(
        purpose="invite",
        role=body.role,
        created_by=principal.user.id,
        ttl=timedelta(days=settings.invite_ttl_days),
        now=now,
    )
    db.add(row)
    audit(
        db,
        "invite.create",
        actor_id=principal.user.id,
        target=row.id,
        role=body.role,
        expires_at=row.expires_at.isoformat(),
        ip=client_address(request),
    )
    await db.commit()
    return _link_created(row, token, link_url(settings, "invite", token))


@router.get("/invites")
async def list_invites(principal: OwnerOrAdmin, db: Db) -> list[PendingLink]:
    """Unused, unexpired links. Admins see member invites only; owners also see reset links."""
    stmt = (
        select(Invite)
        .where(Invite.used_at.is_(None), Invite.expires_at > utcnow())
        .order_by(Invite.created_at)
    )
    if principal.user.role != "owner":
        stmt = stmt.where(Invite.purpose == "invite", Invite.role == "member")
    rows = await db.scalars(stmt)
    return [
        PendingLink(
            id=r.id,
            purpose=as_purpose(r.purpose),
            role=as_role(r.role),
            user_id=r.user_id,
            created_by=r.created_by,
            created_at=r.created_at,
            expires_at=r.expires_at,
        )
        for r in rows
    ]


@router.delete("/invites/{invite_id}", status_code=204)
async def revoke_invite(
    invite_id: uuid.UUID, request: Request, principal: OwnerOrAdmin, db: Db
) -> Response:
    """Revoke an unused link. Admins can only revoke member invites."""
    stmt = select(Invite).where(Invite.id == invite_id, Invite.used_at.is_(None))
    if principal.user.role != "owner":
        stmt = stmt.where(Invite.purpose == "invite", Invite.role == "member")
    row = await db.scalar(stmt)
    if row is None:
        raise api_error(404, "link_not_found", "No such pending link.")
    await db.execute(delete(Invite).where(Invite.id == row.id))
    audit(
        db,
        "invite.revoke",
        actor_id=principal.user.id,
        target=row.id,
        purpose=row.purpose,
        ip=client_address(request),
    )
    await db.commit()
    return Response(status_code=204)


# --- Owner actions on users -------------------------------------------------------------------


@router.put("/{user_id}/role")
async def change_role(
    user_id: uuid.UUID, body: RoleChangeRequest, request: Request, principal: Owner, db: Db
) -> UserInfo:
    """Change another user's role. Owners cannot change their own role, so one always remains.

    A demotion also voids the unused invite links the user created.
    """
    user = await _other_user(db, principal, user_id)
    if user.role != body.role:
        previous = user.role
        user.role = body.role
        if _RANK[body.role] < _RANK[previous]:
            await _void_links_created_by(db, user.id)
        audit(
            db,
            "user.role_change",
            actor_id=principal.user.id,
            target=user.id,
            from_role=previous,
            to_role=body.role,
            ip=client_address(request),
        )
        await db.commit()
    return _user_info(user)


@router.post("/{user_id}/disable")
async def disable_user(user_id: uuid.UUID, request: Request, principal: Owner, db: Db) -> UserInfo:
    """Disable another user: signs them out everywhere and voids their pending links (reset
    links for them and invites they created)."""
    user = await _other_user(db, principal, user_id)
    if user.disabled_at is None:
        now = utcnow()
        user.disabled_at = now
        revoked = await revoke_user_sessions(db, user.id, now)
        await delete_pending_resets(db, user.id)
        await _void_links_created_by(db, user.id)
        audit(
            db,
            "user.disable",
            actor_id=principal.user.id,
            target=user.id,
            sessions_revoked=revoked,
            ip=client_address(request),
        )
        await db.commit()
    return _user_info(user)


@router.post("/{user_id}/enable")
async def enable_user(user_id: uuid.UUID, request: Request, principal: Owner, db: Db) -> UserInfo:
    user = await _other_user(db, principal, user_id)
    if user.disabled_at is not None:
        user.disabled_at = None
        audit(
            db,
            "user.enable",
            actor_id=principal.user.id,
            target=user.id,
            ip=client_address(request),
        )
        await db.commit()
    return _user_info(user)


@router.post("/{user_id}/reset-link", status_code=201, responses=error_responses(409))
async def create_reset_link(
    user_id: uuid.UUID, request: Request, principal: Owner, db: Db, settings: AppSettings
) -> LinkCreated:
    """Issue a single-use password reset link for another user (no email is sent).

    Replaces any earlier unused reset link for that user. The user's sessions stay valid until
    the link is used, so issuing a link cannot be used to sign someone out.
    """
    user = await _other_user(db, principal, user_id)
    if user.disabled_at is not None:
        raise api_error(409, "user_disabled", "Enable this user before resetting the password.")
    now = utcnow()
    await delete_pending_resets(db, user.id)
    token, row = new_link(
        purpose="reset",
        role=user.role,
        created_by=principal.user.id,
        ttl=timedelta(hours=settings.reset_link_ttl_hours),
        now=now,
        user_id=user.id,
    )
    db.add(row)
    audit(
        db,
        "user.reset_link.create",
        actor_id=principal.user.id,
        target=user.id,
        invite_id=str(row.id),
        expires_at=row.expires_at.isoformat(),
        ip=client_address(request),
    )
    await db.commit()
    return _link_created(row, token, link_url(settings, "reset", token))
