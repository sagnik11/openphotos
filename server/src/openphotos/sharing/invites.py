"""Member invites created by sharing an album with an email that has no account.

The invite is a row in the auth service's ``invites`` table, written here in the share's own
transaction, so the pending share and its invite exist together or not at all. It follows the
link contract of the auth service exactly (``auth/src/tokens.ts`` and ``auth/src/accounts.ts``):

* the token is 32 bytes from the OS CSPRNG, base64url without padding (43 characters);
* only SHA-256 of the UTF-8 token is stored (``invites.token_hash``);
* the link is ``{OPENPHOTOS_PUBLIC_URL}/invite#{token}``: the token is in the fragment, so it never
  reaches server or proxy logs or ``Referer``;
* ``library_access='albums'``: the account sees the albums shared with it and nothing else, also
  when the server has a shared library (``openphotos.sharing.library``);
* ``purpose='invite'``, ``role='member'``, ``expires_at`` = now + ``OPENPHOTOS_INVITE_TTL_DAYS``.

The auth service does everything else unchanged: inspecting the link, single use, expiry, and
creating the account. On acceptance it also attaches the pending shares for the email
(``attachPendingShares`` in ``auth/src/accounts.ts``). Why not an HTTP call to the auth service:
the server would need the auth service's address, an authenticated internal route (which the
proxy would otherwise expose under ``/api/auth/*``) and a second transaction that could commit
without the share. The contract is pinned by tests on both sides
(``server/tests/sharing/test_shares_units.py`` and ``auth/test/integration/shares.test.ts``).
"""

import hashlib
import secrets
import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession

from openphotos.db.models import Invite
from openphotos.ids import uuid7

TOKEN_BYTES = 32


def new_token() -> str:
    return secrets.token_urlsafe(TOKEN_BYTES)


def hash_token(token: str) -> bytes:
    return hashlib.sha256(token.encode("utf-8")).digest()


def invite_link(public_url: str, token: str) -> str:
    return f"{public_url}/invite#{token}"


async def create_member_invite(
    db: AsyncSession, *, created_by: uuid.UUID, ttl_days: int
) -> tuple[Invite, str]:
    """A new single-use member invite; returns the row and the token (shown once, not stored)."""
    token = new_token()
    invite = Invite(
        id=uuid7(),
        token_hash=hash_token(token),
        created_by=created_by,
        role="member",
        purpose="invite",
        library_access="albums",
        expires_at=datetime.now(UTC) + timedelta(days=ttl_days),
    )
    db.add(invite)
    await db.flush()
    return invite, token


async def delete_unused(db: AsyncSession, invite_id: uuid.UUID | None) -> None:
    """Deletes an invite that was never used (a share that no longer needs it)."""
    if invite_id is not None:
        await db.execute(delete(Invite).where(Invite.id == invite_id, Invite.used_at.is_(None)))
