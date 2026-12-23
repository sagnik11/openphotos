"""Album sharing by email (SHR-5). The client contract is in server/README.md, "Album sharing".

Owner side (only the album's owner; a recipient gets 403 ``owner_only``, anyone else 404):

* ``POST /api/albums/{id}/shares`` ``{email, role}``: share, or update the role of an existing
  share. ``status`` "shared" (the email has an account: active now) or "invited" (pending, with
  ``inviteUrl`` for the sharer to pass on). Rate-limited per user.
* ``GET /api/albums/{id}/shares``: the shares, pending ones included.
* ``PATCH /api/albums/{id}/shares/{shareId}`` ``{role?, includeLocation?, sendUncleaned?}`` and
  ``DELETE`` (revoke).

Recipient side:

* ``GET /api/shared-albums``: albums shared with the signed-in user.
* ``PATCH /api/shared-albums/{id}`` ``{includeLocation?, sendUncleaned?}``: whether others get the
  locations of the photos this user added.
* ``DELETE /api/shared-albums/{id}``: leave a shared album.

Both: ``GET /api/albums/{id}/location``, how many of one's own files cannot be sent without their
location (OP-063).

Album and asset listing for recipients is the library API (``openphotos.api.library``); reading
media is ``can_read_filter`` (``openphotos.media.access``).
"""

import uuid
from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import AfterValidator, StringConstraints

from openphotos.api.errors import api_error, error_responses
from openphotos.api.keys import require_keys_ready
from openphotos.api.library import Lib, _album, _parse_id
from openphotos.api.schemas import ApiModel, RequestModel
from openphotos.auth.deps import AppSettings, CurrentPrincipal, Db, client_address, reads_only
from openphotos.db.models import AlbumShare
from openphotos.library.albums import AlbumOut
from openphotos.sharing import shares as service
from openphotos.sharing.access import album_access
from openphotos.sharing.cleaning import album_files
from openphotos.sharing.invites import invite_link
from openphotos.sharing.mail import queue_share_email
from openphotos.sharing.shares import ShareError, Sharer, ShareRole, ShareStatus, ShareView
from openphotos.sharing.views import shared_with_me
from openphotos.uploads.runtime import RateLimiter

router = APIRouter(
    tags=["sharing"],
    dependencies=[Depends(require_keys_ready)],
    responses=error_responses(401, 403, 404, 409),
)

_EMAIL_LOCAL = r"[^\s@]{1,64}"
_EMAIL_DOMAIN = r"[^\s@.]+(?:\.[^\s@.]+)+"


def _check_email(value: str) -> str:
    return service.normalise_email(value)


Email = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True,
        min_length=3,
        max_length=320,
        pattern=rf"^{_EMAIL_LOCAL}@{_EMAIL_DOMAIN}$",
    ),
    AfterValidator(_check_email),
]


class ShareCreate(RequestModel):
    email: Email
    role: ShareRole = "viewer"
    # See ``LocationChoice``. Left out: off for a new share, unchanged for an existing one.
    include_location: bool | None = None
    send_uncleaned: bool | None = None


class LocationChoice(RequestModel):
    """What others get to know about where one's own photos in the album were taken. Fields left
    out stay as they are."""

    # They see the photos' locations and download the files as they are. Off: they see none, and
    # the location is taken out of what they download.
    include_location: bool | None = None
    # With ``include_location`` off: files whose location cannot be taken out may be downloaded
    # as they are, location included. Off: those files are not sent.
    send_uncleaned: bool | None = None


class SharePatch(LocationChoice):
    role: ShareRole | None = None


class ShareOut(ApiModel):
    id: uuid.UUID
    email: str  # normalised: trimmed, lowercase
    name: str | None  # the recipient's display name once the share is active
    user_id: uuid.UUID | None  # null while pending
    role: ShareRole
    # The owner's choice for this person, about the owner's photos (see ``LocationChoice``).
    include_location: bool
    send_uncleaned: bool
    status: ShareStatus  # active: the recipient has access; pending: waiting for sign-up
    created_at: datetime
    accepted_at: datetime | None
    # Pending shares: when the invite stops working (null if it was used, revoked or expired:
    # share again to get a new link).
    invite_expires_at: datetime | None


class ShareResult(ApiModel):
    status: Literal["shared", "invited"]
    share: ShareOut
    # "invited" only: the single-use sign-up link, shown this once (only its hash is stored).
    invite_url: str | None
    invite_expires_at: datetime | None
    # True when a notification mail was queued (SMTP configured); delivery happens in the
    # background and never fails the share. False: send ``inviteUrl`` (or the album) yourself.
    email_sent: bool


class AlbumLocationOut(ApiModel):
    """The signed-in user's own files in an album, and what others get of them."""

    files: int  # both files of a RAW+JPEG pair count
    not_removable: int  # the location cannot be taken out of these
    unchecked: int  # not looked at yet (a background job does it once the album is shared)
    # A recipient's choice about the photos they added; null for the album's owner, who chooses
    # per person (``ShareOut``).
    include_location: bool | None
    send_uncleaned: bool | None


def _share_out(share: AlbumShare, name: str | None, invite_expires_at: datetime | None) -> ShareOut:
    role: ShareRole = "contributor" if share.role == "contributor" else "viewer"
    return ShareOut(
        id=share.id,
        email=share.email,
        name=name,
        user_id=share.user_id,
        role=role,
        include_location=share.include_location,
        send_uncleaned=share.send_uncleaned,
        status="active" if share.user_id is not None else "pending",
        created_at=share.created_at,
        accepted_at=share.accepted_at,
        invite_expires_at=invite_expires_at,
    )


def _view_out(view: ShareView) -> ShareOut:
    return _share_out(view.share, view.name, view.invite_expires_at)


def _http(exc: ShareError) -> HTTPException:
    return api_error(exc.status, exc.code, exc.message)


async def rate_limit_shares(
    request: Request, principal: CurrentPrincipal, settings: AppSettings
) -> None:
    limiter: RateLimiter = request.app.state.share_limiter
    wait = limiter.take("share", principal.user.id, settings.share_rate_per_minute)
    if wait > 0:
        raise api_error(
            429,
            "rate_limited",
            "Too many shares; slow down.",
            headers={"Retry-After": str(max(1, round(wait)))},
        )


async def _view(db: Db, album_id: uuid.UUID, share_id: uuid.UUID) -> ShareView:
    for view in await service.list_shares(db, album_id):
        if view.share.id == share_id:
            return view
    raise api_error(404, "not_found", "No such share.")


@router.post(
    "/albums/{album_id}/shares",
    response_model=ShareResult,
    status_code=201,
    responses={200: {"model": ShareResult}, **error_responses(400, 429)},
    dependencies=[Depends(rate_limit_shares)],
)
async def create_share(
    album_id: str,
    body: ShareCreate,
    request: Request,
    response: Response,
    principal: CurrentPrincipal,
    lib: Lib,
    db: Db,
    settings: AppSettings,
) -> ShareResult:
    """Shares the album with ``email`` (201), or updates the role of the share it already has
    (200). Errors: 400 ``cannot_share_with_self``; 403 ``owner_only`` (a recipient),
    ``invite_required`` (a member sharing with an unknown email while members may not invite),
    ``reauth_required`` (an invite needs a sign-in within the last 12 hours); 429
    ``rate_limited``."""
    album = await _album(db, lib, album_id)
    user = principal.user
    sharer = Sharer(
        user_id=user.id,
        email=user.email,
        role=user.role,
        session_created_at=principal.session.created_at,
        ip=client_address(request),
    )
    try:
        outcome = await service.share_album(
            db,
            settings,
            album=album,
            sharer=sharer,
            email=body.email,
            role=body.role,
            include_location=body.include_location,
            send_uncleaned=body.send_uncleaned,
        )
    except ShareError as exc:
        await db.rollback()
        raise _http(exc) from None
    emailed = await queue_share_email(
        db, settings, share=outcome.share, invite_token=outcome.invite_token
    )
    share_id = outcome.share.id
    await db.commit()
    view = await _view(db, album.id, share_id)
    if not outcome.created:
        response.status_code = 200
    return ShareResult(
        status=outcome.status,
        share=_view_out(view),
        invite_url=invite_link(settings.public_url, outcome.invite_token)
        if outcome.invite_token
        else None,
        invite_expires_at=outcome.invite_expires_at,
        email_sent=emailed,
    )


@router.get("/albums/{album_id}/shares", response_model=list[ShareOut])
async def list_shares(album_id: str, lib: Lib, db: Db) -> list[ShareOut]:
    """Who the album is shared with, oldest first; pending shares included."""
    album = await _album(db, lib, album_id)
    return [_view_out(v) for v in await service.list_shares(db, album.id)]


@router.patch("/albums/{album_id}/shares/{share_id}", response_model=ShareOut)
async def update_share(
    album_id: str, share_id: str, body: SharePatch, lib: Lib, db: Db
) -> ShareOut:
    """Changes the role or what this person gets to know about locations. A contributor made a
    viewer keeps what they already added."""
    album = await _album(db, lib, album_id)
    share = await service.get_share(db, album.id, _parse_id(share_id, "share"))
    if share is None:
        raise api_error(404, "not_found", "No such share.")
    if body.role is not None:
        await service.set_role(db, share, body.role, actor_id=lib.user_id)
    await service.set_location(
        db,
        share,
        include_location=body.include_location,
        send_uncleaned=body.send_uncleaned,
        actor_id=lib.user_id,
    )
    await db.commit()
    return _view_out(await _view(db, album.id, share.id))


@router.delete("/albums/{album_id}/shares/{share_id}", status_code=204, response_class=Response)
async def revoke_share(
    album_id: str, share_id: str, request: Request, lib: Lib, db: Db
) -> Response:
    """Revokes the share. From the commit on, the recipient's media requests answer 404 and
    their event streams drop the album. What they contributed leaves the album (it stays in
    their library); a pending share's unused invite is deleted."""
    album = await _album(db, lib, album_id)
    share = await service.get_share(db, album.id, _parse_id(share_id, "share"))
    if share is None:
        raise api_error(404, "not_found", "No such share.")
    await service.end_share(
        db, share, actor_id=lib.user_id, action="album.share.revoke", ip=client_address(request)
    )
    await db.commit()
    return Response(status_code=204)


@router.get("/shared-albums", response_model=list[AlbumOut])
@reads_only
async def list_shared_albums(lib: Lib, db: Db) -> list[AlbumOut]:
    """Albums other people shared with the signed-in user, newest share first, with ``role``,
    ``ownerName`` and ``sharedAt``. Pending shares (no account yet) do not appear anywhere."""
    return await shared_with_me(db, lib.user_id)


@router.get("/albums/{album_id}/location", response_model=AlbumLocationOut)
async def album_location(album_id: str, lib: Lib, db: Db) -> AlbumLocationOut:
    """How many of the signed-in user's own files in the album cannot be sent without their
    location, and for a recipient their choice about their own photos."""
    access = await album_access(db, lib.user_id, lib.library_id, _parse_id(album_id, "album"))
    if access is None:
        raise api_error(404, "not_found", "No such album.")
    return await _album_location(db, lib, access.album.id, access.share)


async def _album_location(
    db: Db, lib: Lib, album_id: uuid.UUID, share: AlbumShare | None
) -> AlbumLocationOut:
    files = await album_files(db, album_id, lib.library_id)
    return AlbumLocationOut(
        files=files.files,
        not_removable=files.not_removable,
        unchecked=files.unchecked,
        include_location=share.own_location if share else None,
        send_uncleaned=share.own_uncleaned if share else None,
    )


@router.patch("/shared-albums/{album_id}", response_model=AlbumLocationOut)
async def set_own_location(
    album_id: str, body: LocationChoice, lib: Lib, db: Db
) -> AlbumLocationOut:
    """A recipient's choice about the photos they added to the album: whether everyone else in it
    (its owner too) gets their locations. The album's owner cannot make it for them."""
    access = await album_access(db, lib.user_id, lib.library_id, _parse_id(album_id, "album"))
    if access is None or access.share is None:
        raise api_error(404, "not_found", "No such album.")
    share = await service.get_share(db, access.album.id, access.share.id)
    if share is None:
        raise api_error(404, "not_found", "No such album.")
    await service.set_own_location(
        db,
        share,
        include_location=body.include_location,
        send_uncleaned=body.send_uncleaned,
        actor_id=lib.user_id,
    )
    await db.commit()
    return await _album_location(db, lib, share.album_id, share)


@router.delete("/shared-albums/{album_id}", status_code=204, response_class=Response)
async def leave_shared_album(album_id: str, request: Request, lib: Lib, db: Db) -> Response:
    """Leaves an album shared with the user (like a revoke by the owner)."""
    ident = _parse_id(album_id, "album")
    share = next(
        (v.share for v in await service.list_shares(db, ident) if v.share.user_id == lib.user_id),
        None,
    )
    if share is None:
        raise api_error(404, "not_found", "No such album.")
    await service.end_share(
        db, share, actor_id=lib.user_id, action="album.share.leave", ip=client_address(request)
    )
    await db.commit()
    return Response(status_code=204)
