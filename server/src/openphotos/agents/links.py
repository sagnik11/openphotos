"""Links to one file, which a connected app gives to the person or fetches itself.

The address holds 256 random bits, of which the database keeps the hash, so a link cannot be guessed
and is not to be found in a backup. It works without a session, because the app has none, for ten
minutes. It belongs to a connection: when that ends, so does the link, and what the person may
no longer see cannot be fetched either. All of that is checked when the file is asked for.

``kind`` says what the link is to: the original of the asset, or something made from it as
``options`` say (for a clip: from which second to which). A new kind is a function in ``KINDS``
that checks the access as ``original`` does; nothing else has to change.
"""

import hashlib
import secrets
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Final

from fastapi import Request, Response
from fastapi.responses import StreamingResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from openphotos.agents.connections import Caller, scopes_of, switched_on
from openphotos.agents.registry import LOOK, Limit
from openphotos.api.assets import media_key, media_target, without_location
from openphotos.api.errors import api_error
from openphotos.api.keys import require_store
from openphotos.api.library import LibraryRef
from openphotos.auth.session import is_disabled, library_id_of, utcnow
from openphotos.crypto.errors import CryptoError
from openphotos.crypto.keks import Kek
from openphotos.crypto.store import EncryptedStore
from openphotos.db.models import AgentLink, Asset, OauthConsent, User
from openphotos.ids import uuid7
from openphotos.keys.errors import KeyLifecycleError
from openphotos.media import access
from openphotos.media.clips import Clip, ClipError, Plan, Video, VideoCuts, load_video
from openphotos.media.delivery import (
    SECURITY_HEADERS,
    VARIANTS,
    DecryptedStream,
    Target,
    content_disposition,
    deliver,
    storage_failure,
)
from openphotos.sharing.cleaning import must_clean
from openphotos.storage.errors import StorageError

#: Everything after this is the secret of a link. Whatever writes addresses down leaves it out
#: (``openphotos.logging``, ``deploy/Caddyfile``).
PREFIX: Final = "/api/agents/files/"
VALID_FOR = timedelta(minutes=10)
_TOKEN_BYTES = 32
#: 64 hexadecimal digits. Cloudflare's own log blanks out what looks like an id in an address,
#: and hexadecimal always does (base64 nearly always).
_TOKEN_LENGTH = 2 * _TOKEN_BYTES

ORIGINAL: Final = "original"
CLIP: Final = "clip"  # options: start, end and quality, as ``VideoCuts.clip`` takes them

#: A clip is cut again each time its link is opened. For each connection.
CLIP_FILES: Final = Limit("clip files", 12)


@dataclass(frozen=True)
class Made:
    token: str
    expires_at: datetime


@dataclass(frozen=True)
class Link:
    kind: str
    options: dict[str, Any]
    asset_id: uuid.UUID
    lib: LibraryRef  # whose link it is
    connection_id: uuid.UUID


def path_of(token: str) -> str:
    return PREFIX + token


def _hash(token: str) -> bytes:
    return hashlib.sha256(token.encode()).digest()


async def create(
    db: AsyncSession,
    caller: Caller,
    asset_id: uuid.UUID,
    kind: str,
    options: dict[str, Any] | None = None,
) -> Made:
    """A link for what the caller may see: check that first. Commits."""
    if kind not in KINDS:
        raise ValueError(f"no such kind of link: {kind}")
    made = Made(secrets.token_hex(_TOKEN_BYTES), utcnow() + VALID_FOR)
    db.add(
        AgentLink(
            id=uuid7(),
            token_hash=_hash(made.token),
            connection_id=caller.connection_id,
            asset_id=asset_id,
            kind=kind,
            options=options,
            expires_at=made.expires_at,
        )
    )
    await db.commit()
    return made


async def find(db: AsyncSession, token: str, now: datetime) -> Link | None:
    """The link, while it is good and its connection is there. One statement."""
    if len(token) != _TOKEN_LENGTH or not token.isascii():
        return None
    row = (
        await db.execute(
            select(
                AgentLink,
                OauthConsent.scopes,
                User,
                library_id_of(User.id).scalar_subquery().label("library_id"),
            )
            .join(OauthConsent, OauthConsent.id == AgentLink.connection_id)
            .join(User, User.id == OauthConsent.user_id)
            .where(
                AgentLink.token_hash == _hash(token),
                AgentLink.expires_at > now,
                switched_on(),
            )
        )
    ).first()
    if row is None or row.library_id is None or is_disabled(row.User, now):
        return None
    if LOOK not in scopes_of(row.scopes):
        return None
    link: AgentLink = row.AgentLink
    return Link(
        kind=link.kind,
        options=link.options or {},
        asset_id=link.asset_id,
        lib=LibraryRef(row.User.id, row.library_id),
        connection_id=link.connection_id,
    )


# --- The original ------------------------------------------------------------------------------


def _gone() -> Exception:
    return api_error(404, "not_found", "No such file.")


async def _in_trash(db: AsyncSession, asset_id: uuid.UUID) -> bool:
    """The owner may read what is in the trash; an app may not."""
    return bool(await db.scalar(select(Asset.trashed_at.is_not(None)).where(Asset.id == asset_id)))


async def _original(
    request: Request, db: AsyncSession, lib: LibraryRef, asset_id: uuid.UUID
) -> tuple[Target, Kek]:
    """The original as this person may have it (``api.assets.get_media``): another person's without
    its location, or not at all when it cannot be taken out."""
    spec = VARIANTS["original"]
    found = await access.readable_objects(db, lib.user_id, asset_id, (spec.role,))
    if found is None or spec.role not in found[1]:
        raise _gone()
    if await _in_trash(db, asset_id):
        raise _gone()
    target = media_target(found[0], found[1][spec.role], spec)
    kek = await media_key(request, db, target)
    await db.rollback()
    if target.library_id != lib.library_id:
        target = await without_location(request, lib.library_id, target, kek)
    return target, kek


async def check_original(
    request: Request, db: AsyncSession, lib: LibraryRef, asset_id: uuid.UUID
) -> None:
    """Raises what fetching the file would answer, before a link to it is given out."""
    await _original(request, db, lib, asset_id)


async def _send_original(request: Request, db: AsyncSession, link: Link) -> Response:
    target, kek = await _original(request, db, link.lib, link.asset_id)
    store = EncryptedStore(await require_store(request, db))
    await db.rollback()  # a video can take minutes
    return await deliver(request, target, store, kek, download=True)


# --- A clip of a video ------------------------------------------------------------------------


async def video_of(
    request: Request, db: AsyncSession, lib: LibraryRef, asset_id: uuid.UUID
) -> tuple[Video, bool] | None:
    """A video as this person may look into it, and whether a clip has to be without its location
    (as in ``_original``). None: there is none that they can see. ``NotAVideo`` for a photo."""
    if await _in_trash(db, asset_id):
        return None
    try:
        video = await load_video(db, request.app.state.keyring, lib.user_id, asset_id)
    except KeyLifecycleError as exc:
        raise api_error(exc.status, exc.code, exc.message) from None
    if video is None:
        return None
    clean = await must_clean(
        db, viewer_library=lib.library_id, library_id=video.library_id, asset_id=asset_id
    )
    return video, clean


def clip_name(video: Video, plan: Plan) -> str:
    """The name of the video, with the second at which the clip begins."""
    stem = video.file_name.rsplit(".", 1)[0] or video.file_name
    return f"{stem} {int(plan.start)}s{plan.extension}"


#: What cannot be done, for the browser of whoever opens the link; else 422.
_STATUS = {"busy": 503, "no_room": 503, "not_ready": 409, "location_not_removable": 403}


async def _send_clip(request: Request, db: AsyncSession, link: Link) -> Response:
    state = request.app.state
    wait = state.agent_limiter.take(CLIP_FILES.name, link.connection_id, CLIP_FILES.per_minute)
    if wait > 0:
        raise api_error(
            429, "rate_limited", "Too many clips.", {"Retry-After": str(max(1, round(wait)))}
        )
    found = await video_of(request, db, link.lib, link.asset_id)
    if found is None:
        raise _gone()
    video, clean = found
    store = EncryptedStore(await require_store(request, db))
    await db.rollback()
    start, end, quality = (link.options[key] for key in ("start", "end", "quality"))
    looking = request.method == "HEAD"
    cuts: VideoCuts = state.agent_looks if looking else state.agent_clips
    make = cuts.plan if looking else cuts.clip
    try:
        plan = await make(store, video, start, end, quality=quality, remove_location=clean)
    except ClipError as exc:
        headers = {"Retry-After": "60"} if exc.code == "busy" else None
        raise api_error(_STATUS.get(exc.code, 422), exc.code, exc.message, headers) from None
    except (CryptoError, StorageError) as exc:
        raise storage_failure(exc, video.for_clip(quality)[0].target) from None
    headers = {"Accept-Ranges": "none", **SECURITY_HEADERS}
    if plan is None:  # HEAD, and only making it would say more
        return StreamingResponse(iter(()), headers=headers)
    headers |= {
        "Content-Type": plan.mime,
        "Content-Length": str(plan.size),
        "Content-Disposition": content_disposition("attachment", clip_name(video, plan)),
    }
    if not isinstance(plan, Clip):
        return Response(headers=headers)
    return DecryptedStream(plan.body, plan.body, status_code=200, headers=headers)


Send = Callable[[Request, AsyncSession, Link], Awaitable[Response]]
KINDS: Final[dict[str, Send]] = {ORIGINAL: _send_original, CLIP: _send_clip}


async def send(request: Request, db: AsyncSession, link: Link) -> Response:
    """Always as a download, which nothing on the way or in the browser may keep."""
    response = await KINDS[link.kind](request, db, link)
    response.headers["Cache-Control"] = "private, no-store, no-transform"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response
