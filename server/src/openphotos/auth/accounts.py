"""Account helpers: invite and password-reset links, user creation, the password policy hook."""

import uuid
from datetime import datetime, timedelta
from typing import Literal

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from openphotos.api.errors import api_error
from openphotos.auth import throttle
from openphotos.auth.passwords import PasswordPolicyError, check_policy
from openphotos.auth.tokens import hash_token, new_token, plausible_token
from openphotos.config import Settings
from openphotos.db.models import Invite, Library, User
from openphotos.ids import uuid7

Purpose = Literal["invite", "reset"]
_PATHS: dict[str, str] = {"invite": "/invite", "reset": "/reset"}


def link_url(settings: Settings, purpose: Purpose, token: str) -> str:
    """The token goes in the fragment, so it never reaches server or proxy logs or Referer."""
    return f"{settings.public_url or ''}{_PATHS[purpose]}#{token}"


def new_link(
    *,
    purpose: Purpose,
    role: str,
    created_by: uuid.UUID,
    ttl: timedelta,
    now: datetime,
    user_id: uuid.UUID | None = None,
) -> tuple[str, Invite]:
    token = new_token()
    row = Invite(
        id=uuid7(),
        token_hash=hash_token(token),
        created_by=created_by,
        role=role,
        purpose=purpose,
        user_id=user_id,
        created_at=now,
        expires_at=now + ttl,
    )
    return token, row


async def resolve_link(
    db: AsyncSession,
    token: str,
    purpose: Purpose | None,
    address: str,
    now: datetime,
    *,
    for_update: bool = False,
) -> tuple[Invite, User | None]:
    """Find a usable link or raise. Unknown tokens count against the client address."""
    locked = await throttle.retry_after(db, [throttle.TOKEN_ADDRESS.key(address)], now)
    if locked is not None:
        raise api_error(
            429,
            "rate_limited",
            "Too many attempts. Try again later.",
            headers={"Retry-After": str(locked)},
        )

    invite: Invite | None = None
    if plausible_token(token):
        stmt = select(Invite).where(Invite.token_hash == hash_token(token))
        if for_update:
            stmt = stmt.with_for_update()
        invite = await db.scalar(stmt)
    target: User | None = None
    if invite is not None and invite.user_id is not None:
        target = await db.get(User, invite.user_id)
    if (
        invite is None
        or (purpose is not None and invite.purpose != purpose)
        or (invite.purpose == "reset" and (target is None or target.disabled_at is not None))
    ):
        await throttle.record_failure(db, throttle.TOKEN_ADDRESS, address, now)
        await db.commit()
        raise api_error(404, "link_invalid", "This link is not valid.")
    if invite.used_at is not None:
        raise api_error(410, "link_used", "This link has already been used.")
    if invite.expires_at <= now:
        raise api_error(410, "link_expired", "This link has expired. Ask for a new one.")
    return invite, target


async def delete_pending_resets(db: AsyncSession, user_id: uuid.UUID) -> None:
    await db.execute(
        delete(Invite).where(
            Invite.user_id == user_id, Invite.purpose == "reset", Invite.used_at.is_(None)
        )
    )


def enforce_policy(password: str, *, email: str, display_name: str) -> None:
    try:
        check_policy(password, email=email, display_name=display_name)
    except PasswordPolicyError as exc:
        raise api_error(400, exc.code, exc.message) from exc


async def find_user_by_email(db: AsyncSession, email: str) -> User | None:
    return await db.scalar(select(User).where(func.lower(User.email) == email.lower()))


async def users_exist(db: AsyncSession) -> bool:
    return await db.scalar(select(User.id).limit(1)) is not None


async def library_of(db: AsyncSession, user_id: uuid.UUID) -> uuid.UUID | None:
    return await db.scalar(
        select(Library.id).where(Library.owner_id == user_id).order_by(Library.created_at)
    )


async def create_user_with_library(
    db: AsyncSession,
    *,
    email: str,
    display_name: str,
    role: str,
    password_hash: str,
    now: datetime,
) -> tuple[User, Library]:
    """Each user gets one private library (09 Q19 default)."""
    user = User(
        id=uuid7(),
        email=email,
        display_name=display_name,
        role=role,
        password_hash=password_hash,
        created_at=now,
    )
    db.add(user)
    await db.flush()
    library = Library(id=uuid7(), owner_id=user.id, name=f"{display_name}'s library")
    db.add(library)
    await db.flush()
    return user, library
