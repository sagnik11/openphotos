"""Creating, listing, changing and revoking album shares (SHR-5).

Only an album's owner shares it. Sharing with an email:

* that has an account: the share is active at once (``status`` "shared");
* that has none: a pending share plus a member invite (``openphotos.sharing.invites``), when the
  sharer is an owner or admin, or any member if ``OPENPHOTOS_MEMBERS_CAN_INVITE`` is on. Otherwise
  403 ``invite_required``. The invite path also needs a recent sign-in (``reauth_required``, the
  same 12-hour rule as invites created in the auth service), because an invite creates an account.

Sharing the same email again updates the role (and, for a pending share, replaces its invite with
a new one, so the sharer gets a fresh link; the old link stops working). If the email has an
account by then, the pending share becomes active.

Revoking (or a recipient leaving) deletes the share, takes the recipient's own contributions out
of the album (they stay in the recipient's library), and deletes the share's unused invite.
Every function here leaves the commit to the caller.
"""

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Literal

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from openphotos.auth.audit import audit
from openphotos.auth.library import library_of
from openphotos.config import Settings
from openphotos.db.models import Album, AlbumAsset, AlbumShare, Asset, Invite, User
from openphotos.ids import uuid7
from openphotos.library.albums import touch
from openphotos.sharing import invites
from openphotos.sharing.cleaning import enqueue_album_check

ShareRole = Literal["viewer", "contributor"]
ShareStatus = Literal["active", "pending"]


class ShareError(Exception):
    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


@dataclass(frozen=True)
class Sharer:
    """The signed-in user who shares (always the album's owner)."""

    user_id: uuid.UUID
    email: str
    role: str  # owner | admin | member (instance role)
    session_created_at: datetime
    ip: str | None = None


@dataclass(frozen=True)
class ShareOutcome:
    share: AlbumShare
    created: bool
    status: Literal["shared", "invited"]
    invite_token: str | None = None
    invite_expires_at: datetime | None = None


@dataclass(frozen=True)
class ShareView:
    share: AlbumShare
    name: str | None  # the recipient's display name, once the share is active
    invite_expires_at: datetime | None  # pending share with a usable invite


def normalise_email(raw: str) -> str:
    return raw.strip().lower()


def _fresh(sharer: Sharer, settings: Settings) -> bool:
    created = sharer.session_created_at
    if created.tzinfo is None:
        created = created.replace(tzinfo=UTC)
    return datetime.now(UTC) - created <= timedelta(hours=settings.elevated_session_hours)


async def share_album(
    db: AsyncSession,
    settings: Settings,
    *,
    album: Album,
    sharer: Sharer,
    email: str,
    role: ShareRole,
    include_location: bool | None = None,
    send_uncleaned: bool | None = None,
) -> ShareOutcome:
    """``include_location`` and ``send_uncleaned`` (``openphotos.sharing.location``): None keeps
    what an existing share says, and is off for a new one."""
    email = normalise_email(email)
    if email == normalise_email(sharer.email):
        raise ShareError(400, "cannot_share_with_self", "You cannot share an album with yourself.")
    # Serialises share changes of this album (two tabs sharing with the same email at once).
    await db.execute(select(Album.id).where(Album.id == album.id).with_for_update())
    recipient = await db.scalar(select(User).where(User.email == email))
    existing = await db.scalar(
        select(AlbumShare)
        .where(AlbumShare.album_id == album.id, AlbumShare.email == email)
        .with_for_update()
    )
    now = datetime.now(UTC)

    if recipient is not None:
        if recipient.id == sharer.user_id:  # another spelling of the sharer's own address
            raise ShareError(
                400, "cannot_share_with_self", "You cannot share an album with yourself."
            )
        if existing is None:
            share = AlbumShare(
                id=uuid7(),
                album_id=album.id,
                library_id=album.library_id,
                email=email,
                user_id=recipient.id,
                role=role,
                created_by=sharer.user_id,
                accepted_at=now,
            )
            db.add(share)
        else:
            share = existing
            share.role = role
            share.updated_at = now
            if share.user_id is None:
                stale_invite, share.invite_id = share.invite_id, None
                share.user_id, share.accepted_at = recipient.id, now
                await db.flush()
                await invites.delete_unused(db, stale_invite)
        _set_location(share, include_location, send_uncleaned)
        await db.flush()
        await touch(db, album.id)
        await enqueue_album_check(db, album.id)
        audit(
            db,
            "album.share",
            actor_id=sharer.user_id,
            target=album.id,
            share_id=str(share.id),
            recipient_id=str(recipient.id),
            role=role,
            include_location=share.include_location,
            ip=sharer.ip,
        )
        return ShareOutcome(share=share, created=existing is None, status="shared")

    if sharer.role not in ("owner", "admin") and not settings.members_can_invite:
        raise ShareError(
            403,
            "invite_required",
            "This person has no account here. Ask an admin to invite them first.",
        )
    if not _fresh(sharer, settings):
        raise ShareError(403, "reauth_required", "Sign in again to continue.")
    invite, token = await invites.create_member_invite(
        db, created_by=sharer.user_id, ttl_days=settings.invite_ttl_days
    )
    if existing is None:
        share = AlbumShare(
            id=uuid7(),
            album_id=album.id,
            library_id=album.library_id,
            email=email,
            role=role,
            invite_id=invite.id,
            created_by=sharer.user_id,
        )
        db.add(share)
    else:
        share = existing
        stale_invite = share.invite_id
        share.role, share.invite_id, share.updated_at = role, invite.id, now
        await db.flush()
        await invites.delete_unused(db, stale_invite)
    _set_location(share, include_location, send_uncleaned)
    await db.flush()
    await touch(db, album.id)
    await enqueue_album_check(db, album.id)
    audit(
        db,
        "invite.create",
        actor_id=sharer.user_id,
        target=invite.id,
        role="member",
        via="album_share",
        expires_at=invite.expires_at.isoformat(),
        ip=sharer.ip,
    )
    audit(
        db,
        "album.share",
        actor_id=sharer.user_id,
        target=album.id,
        share_id=str(share.id),
        invite_id=str(invite.id),
        role=role,
        include_location=share.include_location,
        ip=sharer.ip,
    )
    return ShareOutcome(
        share=share,
        created=existing is None,
        status="invited",
        invite_token=token,
        invite_expires_at=invite.expires_at,
    )


async def list_shares(db: AsyncSession, album_id: uuid.UUID) -> list[ShareView]:
    rows = await db.execute(
        select(AlbumShare, User.display_name, Invite.expires_at, Invite.used_at)
        .outerjoin(User, User.id == AlbumShare.user_id)
        .outerjoin(Invite, Invite.id == AlbumShare.invite_id)
        .where(AlbumShare.album_id == album_id)
        .order_by(AlbumShare.created_at, AlbumShare.id)
        .execution_options(populate_existing=True)
    )
    now = datetime.now(UTC)
    out = []
    for share, name, expires, used in rows.tuples():
        usable = share.user_id is None and expires is not None and used is None and expires > now
        out.append(ShareView(share=share, name=name, invite_expires_at=expires if usable else None))
    return out


async def get_share(
    db: AsyncSession, album_id: uuid.UUID, share_id: uuid.UUID
) -> AlbumShare | None:
    return await db.scalar(
        select(AlbumShare)
        .where(AlbumShare.id == share_id, AlbumShare.album_id == album_id)
        .with_for_update()
    )


async def set_role(
    db: AsyncSession, share: AlbumShare, role: ShareRole, *, actor_id: uuid.UUID
) -> AlbumShare:
    """Changes the role. A contributor made a viewer keeps what they added; they cannot add or
    remove anything from now on (the owner can still remove it)."""
    if share.role != role:
        share.role = role
        share.updated_at = datetime.now(UTC)
        await db.flush()
        await touch(db, share.album_id)
        audit(
            db, "album.share.role", actor_id=actor_id, target=share.album_id,
            share_id=str(share.id), role=role,
        )  # fmt: skip
    return share


def _set_location(share: AlbumShare, include: bool | None, uncleaned: bool | None) -> bool:
    before = (share.include_location, share.send_uncleaned)
    if include is not None:
        share.include_location = include
    if uncleaned is not None:
        share.send_uncleaned = uncleaned
    return before != (share.include_location, share.send_uncleaned)


async def set_location(
    db: AsyncSession,
    share: AlbumShare,
    *,
    include_location: bool | None,
    send_uncleaned: bool | None,
    actor_id: uuid.UUID,
) -> None:
    """The album owner's choice for this person, about the owner's own photos."""
    if _set_location(share, include_location, send_uncleaned):
        await _location_changed(db, share, actor_id, by="owner")


async def set_own_location(
    db: AsyncSession,
    share: AlbumShare,
    *,
    include_location: bool | None,
    send_uncleaned: bool | None,
    actor_id: uuid.UUID,
) -> None:
    """The choice of the person this share belongs to, about the photos they added, for everyone
    who sees the album."""
    before = (share.own_location, share.own_uncleaned)
    if include_location is not None:
        share.own_location = include_location
    if send_uncleaned is not None:
        share.own_uncleaned = send_uncleaned
    if before != (share.own_location, share.own_uncleaned):
        await _location_changed(db, share, actor_id, by="contributor")


async def _location_changed(
    db: AsyncSession, share: AlbumShare, actor_id: uuid.UUID, *, by: str
) -> None:
    share.updated_at = datetime.now(UTC)
    await db.flush()
    await touch(db, share.album_id)
    own = by == "contributor"
    audit(
        db, "album.share.location", actor_id=actor_id, target=share.album_id,
        share_id=str(share.id), by=by,
        include_location=share.own_location if own else share.include_location,
        send_uncleaned=share.own_uncleaned if own else share.send_uncleaned,
    )  # fmt: skip


async def remove_contributions(db: AsyncSession, share: AlbumShare) -> int:
    """Takes the recipient's own assets out of the album (they stay in their library)."""
    if share.user_id is None:
        return 0
    library_id = await library_of(db, share.user_id)
    if library_id is None:
        return 0
    result = await db.execute(
        delete(AlbumAsset)
        .where(
            AlbumAsset.album_id == share.album_id,
            AlbumAsset.asset_id.in_(select(Asset.id).where(Asset.library_id == library_id)),
        )
        .returning(AlbumAsset.asset_id)
    )
    return len(result.all())


async def end_share(
    db: AsyncSession, share: AlbumShare, *, actor_id: uuid.UUID, action: str, ip: str | None
) -> None:
    """Revokes (``album.share.revoke``) or leaves (``album.share.leave``) a share: effective for
    media requests from the commit on, and pushed to the recipient's event streams."""
    removed = await remove_contributions(db, share)
    invite_id = share.invite_id
    album_id = share.album_id
    await db.delete(share)
    await db.flush()
    await invites.delete_unused(db, invite_id)
    await touch(db, album_id)
    audit(
        db, action, actor_id=actor_id, target=album_id, share_id=str(share.id),
        recipient_id=str(share.user_id) if share.user_id else None,
        contributions_removed=removed, ip=ip,
    )  # fmt: skip
