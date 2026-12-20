"""/api/auth: first-run setup, sign-in, sessions, password change, invite and reset links."""

import uuid

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from openphotos.api.errors import api_error, error_responses
from openphotos.api.keys import on_library_created
from openphotos.api.schemas import (
    InviteAcceptRequest,
    LinkInfo,
    LinkTokenRequest,
    LoginRequest,
    Me,
    PasswordChangeRequest,
    PasswordResetRequest,
    SessionInfo,
    SetupRequest,
    SetupStatus,
    as_purpose,
    as_role,
)
from openphotos.auth import throttle
from openphotos.auth.accounts import (
    create_user_with_library,
    enforce_policy,
    find_user_by_email,
    library_of,
    resolve_link,
    users_exist,
)
from openphotos.auth.audit import audit
from openphotos.auth.cookies import clear_session_cookie, read_session_cookie, set_session_cookie
from openphotos.auth.deps import (
    AppSettings,
    CurrentPrincipal,
    Db,
    client_address,
    user_agent,
)
from openphotos.auth.passwords import hash_password, needs_rehash, verify_password
from openphotos.auth.sessions import (
    cookie_max_age,
    create_session,
    is_active,
    revoke_by_token,
    revoke_user_sessions,
    utcnow,
)
from openphotos.auth.tokens import tokens_equal
from openphotos.db.models import Session as AuthSession
from openphotos.db.models import User

# Serializes first-run setup across concurrent requests and API processes ("op-setup").
SETUP_LOCK_ID = 0x6F702D7365747570


async def no_store(response: Response) -> None:
    response.headers["Cache-Control"] = "no-store"


router = APIRouter(
    prefix="/auth",
    tags=["auth"],
    dependencies=[Depends(no_store)],
    responses=error_responses(400, 401, 403, 429),
)


def _rate_limited(seconds: int) -> HTTPException:
    return api_error(
        429,
        "rate_limited",
        "Too many attempts. Try again later.",
        headers={"Retry-After": str(seconds)},
    )


async def _me(db: Db, user: User) -> Me:
    return Me(
        id=user.id,
        email=user.email,
        display_name=user.display_name,
        role=as_role(user.role),
        library_id=await library_of(db, user.id),
        created_at=user.created_at,
    )


# --- First-run setup --------------------------------------------------------------------------


@router.get("/setup")
async def setup_status(db: Db, settings: AppSettings) -> SetupStatus:
    """Whether the instance still needs its owner account. Needs no session."""
    return SetupStatus(
        needs_setup=not await users_exist(db),
        setup_token_required=settings.setup_token_required,
    )


@router.post("/setup", status_code=201, responses=error_responses(409))
async def setup(
    body: SetupRequest, request: Request, response: Response, db: Db, settings: AppSettings
) -> Me:
    """Create the owner account and its library, and sign in. Works only while no user exists.

    Needs the setup token from the server log unless ``OPENPHOTOS_SETUP_TOKEN_REQUIRED=false``.
    """
    enforce_policy(body.password, email=body.email, display_name=body.display_name)
    now = utcnow()
    address = client_address(request)
    locked = await throttle.retry_after(db, [throttle.TOKEN_ADDRESS.key(address)], now)
    if locked is not None:
        raise _rate_limited(locked)

    # Held until commit: a second concurrent setup waits here, then sees the owner and stops.
    await db.execute(select(func.pg_advisory_xact_lock(SETUP_LOCK_ID)))
    if await users_exist(db):
        raise api_error(409, "setup_complete", "This server is already set up.")
    if settings.setup_token_required and not (
        body.setup_token and tokens_equal(request.app.state.setup_token, body.setup_token)
    ):
        await throttle.record_failure(db, throttle.TOKEN_ADDRESS, address, now)
        audit(db, "setup.failure", reason="invalid_setup_token", ip=address)
        await db.commit()
        raise api_error(403, "invalid_setup_token", "The setup token is not correct.")

    user, library = await create_user_with_library(
        db,
        email=body.email,
        display_name=body.display_name,
        role="owner",
        password_hash=await hash_password(body.password),
        now=now,
    )
    await on_library_created(request, db, library.id, actor_id=user.id)
    token, _ = create_session(db, user.id, settings, user_agent(request), now)
    audit(db, "setup.complete", actor_id=user.id, target=user.id, library_id=str(library.id))
    audit(db, "auth.login.success", actor_id=user.id, target=user.id, ip=address)
    await db.commit()
    set_session_cookie(response, settings, token, cookie_max_age(settings))
    return await _me(db, user)


# --- Sign-in and sessions ---------------------------------------------------------------------


@router.post("/login")
async def login(
    body: LoginRequest, request: Request, response: Response, db: Db, settings: AppSettings
) -> Me:
    """Sign in with email and password.

    Unknown accounts and wrong passwords get the same 401 ``invalid_credentials`` after the same
    amount of work. Repeated failures lock the account and the address with backoff (429).
    """
    now = utcnow()
    address = client_address(request)
    locked = await throttle.retry_after(
        db,
        [throttle.LOGIN_ACCOUNT.key(body.email), throttle.LOGIN_ADDRESS.key(address)],
        now,
    )
    if locked is not None:
        raise _rate_limited(locked)

    user = await find_user_by_email(db, body.email)
    ok = await verify_password(user.password_hash if user else None, body.password)
    if not ok or user is None:
        lock = await throttle.record_failure(db, throttle.LOGIN_ACCOUNT, body.email, now)
        await throttle.record_failure(db, throttle.LOGIN_ADDRESS, address, now)
        audit(
            db,
            "auth.login.failure",
            target=user.id if user else None,
            reason="invalid_credentials",
            ip=address,
            locked_seconds=int(lock.total_seconds()) if lock else None,
        )
        await db.commit()
        raise api_error(401, "invalid_credentials", "The email or password is not correct.")

    if user.disabled_at is not None:
        # Only reachable with the right password, so it reveals nothing to a guesser.
        audit(db, "auth.login.failure", target=user.id, reason="account_disabled", ip=address)
        await db.commit()
        raise api_error(403, "account_disabled", "This account has been disabled.")

    await throttle.clear(db, throttle.LOGIN_ACCOUNT, body.email)
    if needs_rehash(user.password_hash or ""):
        user.password_hash = await hash_password(body.password)
    # Rotate: a session the browser already had is ended, never reused.
    if old := read_session_cookie(request, settings):
        await revoke_by_token(db, old, now)
    token, _ = create_session(db, user.id, settings, user_agent(request), now)
    audit(db, "auth.login.success", actor_id=user.id, target=user.id, ip=address)
    await db.commit()
    set_session_cookie(response, settings, token, cookie_max_age(settings))
    return await _me(db, user)


@router.post("/logout", status_code=204)
async def logout(request: Request, db: Db, settings: AppSettings) -> Response:
    """End the current session (if any) and clear the cookie."""
    if token := read_session_cookie(request, settings):
        await revoke_by_token(db, token, utcnow())
        await db.commit()
    response = Response(status_code=204)
    clear_session_cookie(response, settings)
    return response


@router.post("/logout-all", status_code=204)
async def logout_all(
    request: Request, principal: CurrentPrincipal, db: Db, settings: AppSettings
) -> Response:
    """End every session of the signed-in user, including this one."""
    count = await revoke_user_sessions(db, principal.user.id, utcnow())
    audit(
        db,
        "auth.logout_all",
        actor_id=principal.user.id,
        target=principal.user.id,
        sessions=count,
        ip=client_address(request),
    )
    await db.commit()
    response = Response(status_code=204)
    clear_session_cookie(response, settings)
    return response


@router.get("/me")
async def me(principal: CurrentPrincipal, db: Db) -> Me:
    return await _me(db, principal.user)


@router.get("/sessions")
async def list_sessions(
    principal: CurrentPrincipal, db: Db, settings: AppSettings
) -> list[SessionInfo]:
    """The signed-in user's live sessions, most recently used first."""
    now = utcnow()
    rows = await db.scalars(
        select(AuthSession)
        .where(
            AuthSession.user_id == principal.user.id,
            AuthSession.revoked_at.is_(None),
            AuthSession.expires_at > now,
        )
        .order_by(AuthSession.last_used_at.desc())
    )
    return [
        SessionInfo(
            id=s.id,
            device=s.device,
            created_at=s.created_at,
            last_used_at=s.last_used_at,
            expires_at=s.expires_at,
            current=s.id == principal.session.id,
        )
        for s in rows
        if is_active(s, settings, now)
    ]


@router.delete("/sessions/{session_id}", status_code=204, responses=error_responses(404))
async def revoke_session(
    session_id: uuid.UUID, principal: CurrentPrincipal, db: Db, settings: AppSettings
) -> Response:
    """Revoke one of the signed-in user's sessions. Other users' sessions are "not found"."""
    row = await db.scalar(
        select(AuthSession).where(
            AuthSession.id == session_id,
            AuthSession.user_id == principal.user.id,
            AuthSession.revoked_at.is_(None),
        )
    )
    if row is None:
        raise api_error(404, "session_not_found", "No such session.")
    row.revoked_at = utcnow()
    await db.commit()
    response = Response(status_code=204)
    if row.id == principal.session.id:
        clear_session_cookie(response, settings)
    return response


@router.post("/password", status_code=204)
async def change_password(
    body: PasswordChangeRequest, request: Request, principal: CurrentPrincipal, db: Db
) -> Response:
    """Change the password. Needs the current one; signs out every other session."""
    user = principal.user
    now = utcnow()
    address = client_address(request)
    key_value = str(user.id)
    locked = await throttle.retry_after(db, [throttle.PASSWORD_CHANGE.key(key_value)], now)
    if locked is not None:
        raise _rate_limited(locked)
    if not await verify_password(user.password_hash, body.current_password):
        await throttle.record_failure(db, throttle.PASSWORD_CHANGE, key_value, now)
        audit(
            db,
            "user.password_change.failure",
            actor_id=user.id,
            target=user.id,
            reason="invalid_current_password",
            ip=address,
        )
        await db.commit()
        raise api_error(400, "invalid_current_password", "The current password is not correct.")
    enforce_policy(body.new_password, email=user.email, display_name=user.display_name)

    user.password_hash = await hash_password(body.new_password)
    revoked = await revoke_user_sessions(db, user.id, now, keep=principal.session.id)
    await throttle.clear(db, throttle.PASSWORD_CHANGE, key_value)
    audit(
        db,
        "user.password_change",
        actor_id=user.id,
        target=user.id,
        other_sessions_revoked=revoked,
        ip=address,
    )
    await db.commit()
    return Response(status_code=204)


# --- Invite and reset links -------------------------------------------------------------------


@router.post("/invites/inspect", responses=error_responses(404, 410))
async def inspect_link(body: LinkTokenRequest, request: Request, db: Db) -> LinkInfo:
    """Describe an invite or reset link before it is used. Needs no session.

    The token travels in the body, not the URL, so it stays out of access logs.
    """
    invite, target = await resolve_link(db, body.token, None, client_address(request), utcnow())
    return LinkInfo(
        purpose=as_purpose(invite.purpose),
        role=as_role(invite.role),
        expires_at=invite.expires_at,
        email=target.email if target else None,
        display_name=target.display_name if target else None,
    )


@router.post("/invites/accept", status_code=201, responses=error_responses(404, 409, 410))
async def accept_invite(
    body: InviteAcceptRequest,
    request: Request,
    response: Response,
    db: Db,
    settings: AppSettings,
) -> Me:
    """Create an account from an invite link, with its own private library, and sign in."""
    if not body.acknowledge_operator_access:
        raise api_error(
            400,
            "acknowledgement_required",
            "Confirm that you understand the server operator can access your photos.",
        )
    enforce_policy(body.password, email=body.email, display_name=body.display_name)
    now = utcnow()
    address = client_address(request)
    invite, _ = await resolve_link(db, body.token, "invite", address, now, for_update=True)
    if await find_user_by_email(db, body.email) is not None:
        raise api_error(409, "email_taken", "An account with this email already exists.")

    password_hash = await hash_password(body.password)
    try:
        user, library = await create_user_with_library(
            db,
            email=body.email,
            display_name=body.display_name,
            role=invite.role,
            password_hash=password_hash,
            now=now,
        )
        await on_library_created(request, db, library.id, actor_id=user.id)
        invite.used_at = now
        invite.used_by = user.id
        token, _ = create_session(db, user.id, settings, user_agent(request), now)
        audit(
            db,
            "invite.accept",
            actor_id=user.id,
            target=user.id,
            invite_id=str(invite.id),
            role=invite.role,
            library_id=str(library.id),
            ip=address,
        )
        await db.commit()
    except IntegrityError as exc:  # the same email accepted concurrently via another invite
        await db.rollback()
        raise api_error(409, "email_taken", "An account with this email already exists.") from exc
    set_session_cookie(response, settings, token, cookie_max_age(settings))
    return await _me(db, user)


@router.post("/reset", responses=error_responses(404, 410))
async def reset_password(
    body: PasswordResetRequest,
    request: Request,
    response: Response,
    db: Db,
    settings: AppSettings,
) -> Me:
    """Set a new password with an owner-issued reset link; ends all the user's sessions."""
    now = utcnow()
    address = client_address(request)
    invite, user = await resolve_link(db, body.token, "reset", address, now, for_update=True)
    if user is None:  # resolve_link guarantees a live target for reset links
        raise api_error(404, "link_invalid", "This link is not valid.")
    enforce_policy(body.new_password, email=user.email, display_name=user.display_name)

    user.password_hash = await hash_password(body.new_password)
    invite.used_at = now
    invite.used_by = user.id
    revoked = await revoke_user_sessions(db, user.id, now)
    await throttle.clear(db, throttle.LOGIN_ACCOUNT, user.email)
    token, _ = create_session(db, user.id, settings, user_agent(request), now)
    audit(
        db,
        "user.password_reset",
        actor_id=user.id,
        target=user.id,
        invite_id=str(invite.id),
        sessions_revoked=revoked,
        ip=address,
    )
    await db.commit()
    set_session_cookie(response, settings, token, cookie_max_age(settings))
    return await _me(db, user)
