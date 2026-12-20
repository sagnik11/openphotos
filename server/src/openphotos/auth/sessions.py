"""Server-side sessions.

A session is valid while it is not revoked, ``expires_at`` is in the future, it is younger than
``session_max_days`` (absolute lifetime) and its user is not disabled. Use slides ``expires_at``
forward by ``session_idle_days``, never past the absolute limit. To limit writes, use is
recorded at most once per ``TOUCH_INTERVAL``.
"""

import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from openphotos.auth.tokens import hash_token, new_token, plausible_token
from openphotos.config import Settings
from openphotos.db.models import Session as AuthSession
from openphotos.db.models import User
from openphotos.ids import uuid7

TOUCH_INTERVAL = timedelta(minutes=5)
_DEVICE_MAX = 200


def utcnow() -> datetime:
    return datetime.now(UTC)


def _idle(settings: Settings) -> timedelta:
    return timedelta(days=settings.session_idle_days)


def _absolute(settings: Settings) -> timedelta:
    return timedelta(days=settings.session_max_days)


def cookie_max_age(settings: Settings) -> int:
    """The cookie outlives idle expiry; the server decides when the session ends."""
    return int(_absolute(settings).total_seconds())


def create_session(
    db: AsyncSession, user_id: uuid.UUID, settings: Settings, device: str | None, now: datetime
) -> tuple[str, AuthSession]:
    """Add a new session row; returns the cookie token (only its hash is stored)."""
    token = new_token()
    row = AuthSession(
        id=uuid7(),
        user_id=user_id,
        token_hash=hash_token(token),
        device=device[:_DEVICE_MAX] if device else None,
        created_at=now,
        last_used_at=now,
        expires_at=now + min(_idle(settings), _absolute(settings)),
    )
    db.add(row)
    return token, row


def is_active(session: AuthSession, settings: Settings, now: datetime) -> bool:
    return (
        session.revoked_at is None
        and session.expires_at > now
        and session.created_at + _absolute(settings) > now
    )


async def load_session(
    db: AsyncSession, token: str, settings: Settings, now: datetime
) -> tuple[AuthSession, User] | None:
    if not plausible_token(token):
        return None
    row = (
        await db.execute(
            select(AuthSession, User)
            .join(User, User.id == AuthSession.user_id)
            .where(AuthSession.token_hash == hash_token(token))
        )
    ).first()
    if row is None:
        return None
    session, user = row
    if not is_active(session, settings, now) or user.disabled_at is not None:
        return None
    return session, user


def touch(session: AuthSession, settings: Settings, now: datetime) -> bool:
    """Slide the expiry if the last recorded use is old enough; True if the row changed."""
    if now - session.last_used_at < TOUCH_INTERVAL:
        return False
    session.last_used_at = now
    session.expires_at = min(now + _idle(settings), session.created_at + _absolute(settings))
    return True


async def revoke_by_token(db: AsyncSession, token: str, now: datetime) -> None:
    if not plausible_token(token):
        return
    await db.execute(
        update(AuthSession)
        .where(AuthSession.token_hash == hash_token(token), AuthSession.revoked_at.is_(None))
        .values(revoked_at=now)
    )


async def revoke_user_sessions(
    db: AsyncSession, user_id: uuid.UUID, now: datetime, *, keep: uuid.UUID | None = None
) -> int:
    """Revoke every live session of a user, except ``keep``; returns how many."""
    stmt = update(AuthSession).where(
        AuthSession.user_id == user_id, AuthSession.revoked_at.is_(None)
    )
    if keep is not None:
        stmt = stmt.where(AuthSession.id != keep)
    result = await db.execute(stmt.values(revoked_at=now).returning(AuthSession.id))
    return len(result.all())
