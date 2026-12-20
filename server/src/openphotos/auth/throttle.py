"""Failure counting, lockout and backoff, stored in Postgres (03-architecture.md section 7).

Each policy keys rows by a scope plus a SHA-256 fingerprint of the account (normalized email or
user id) or the client address, so raw identifiers are not stored. After ``free_failures``
failures inside ``reset_after`` of each other, every further failure locks the key for
``base_delay * 2**n``, capped at ``max_delay``. While a key is locked, requests are refused with
429 and ``Retry-After`` before any password is checked, and refused attempts do not extend the
lock. A success clears the account key but not the address key, so one valid account cannot be
used to reset an address's counter.

Per-account keys use the email as typed, so unknown and known accounts lock identically (no
enumeration). The cost is that anyone can lock an account for up to ``max_delay`` at a time by
guessing; the cap keeps that a nuisance rather than a denial of service.
"""

import math
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import case, delete, or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from openphotos.auth.tokens import fingerprint
from openphotos.db.models import AuthThrottle


@dataclass(frozen=True)
class Policy:
    scope: str
    free_failures: int
    base_delay: timedelta = timedelta(seconds=30)
    max_delay: timedelta = timedelta(minutes=15)
    reset_after: timedelta = timedelta(hours=24)

    def key(self, value: str) -> str:
        return f"{self.scope}:{fingerprint(value)}"

    def lock_for(self, failures: int) -> timedelta | None:
        """Lock duration after ``failures`` consecutive failures, or None if not locked."""
        over = failures - self.free_failures
        if over <= 0:
            return None
        seconds = self.base_delay.total_seconds() * 2 ** min(over - 1, 30)
        return min(timedelta(seconds=seconds), self.max_delay)


LOGIN_ACCOUNT = Policy("login-account", free_failures=5)
LOGIN_ADDRESS = Policy("login-address", free_failures=20)
# Invite, reset and setup tokens are 256-bit (setup: 192-bit), so guessing is hopeless anyway;
# this keeps scanners from hammering the endpoints.
TOKEN_ADDRESS = Policy("token-address", free_failures=10)
PASSWORD_CHANGE = Policy("password-change", free_failures=5)

_PRUNE_ONE_IN = 100


async def retry_after(db: AsyncSession, keys: list[str], now: datetime) -> int | None:
    """Seconds until every one of ``keys`` is unlocked, or None if none is locked."""
    latest = await db.scalar(
        select(AuthThrottle.locked_until)
        .where(AuthThrottle.key.in_(keys), AuthThrottle.locked_until > now)
        .order_by(AuthThrottle.locked_until.desc())
        .limit(1)
    )
    if latest is None:
        return None
    return max(1, math.ceil((latest - now).total_seconds()))


async def record_failure(
    db: AsyncSession, policy: Policy, value: str, now: datetime
) -> timedelta | None:
    """Count one failure; returns the new lock duration if this failure started a lock."""
    key = policy.key(value)
    stmt = insert(AuthThrottle).values(key=key, failures=1, last_failure_at=now, locked_until=None)
    stmt = stmt.on_conflict_do_update(
        index_elements=[AuthThrottle.key],
        set_={
            "failures": case(
                (AuthThrottle.last_failure_at < now - policy.reset_after, 1),
                else_=AuthThrottle.failures + 1,
            ),
            "last_failure_at": now,
        },
    ).returning(AuthThrottle.failures)
    failures = (await db.execute(stmt)).scalar_one()
    lock = policy.lock_for(failures)
    if lock is not None:
        await db.execute(
            update(AuthThrottle).where(AuthThrottle.key == key).values(locked_until=now + lock)
        )
    if secrets.randbelow(_PRUNE_ONE_IN) == 0:
        await prune(db, now)
    return lock


async def clear(db: AsyncSession, policy: Policy, value: str) -> None:
    await db.execute(delete(AuthThrottle).where(AuthThrottle.key == policy.key(value)))


async def prune(db: AsyncSession, now: datetime) -> None:
    """Drop rows that no longer affect any decision (bounded table growth)."""
    longest = max(p.reset_after for p in (LOGIN_ACCOUNT, LOGIN_ADDRESS, TOKEN_ADDRESS))
    await db.execute(
        delete(AuthThrottle).where(
            AuthThrottle.last_failure_at < now - longest,
            or_(AuthThrottle.locked_until.is_(None), AuthThrottle.locked_until < now),
        )
    )
