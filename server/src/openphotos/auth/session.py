"""Validating Better Auth sessions in FastAPI (the session cookie contract).

The auth service (``auth/``, Better Auth) signs users in and sets the session cookie; FastAPI
only reads it. Validation is local, against the shared database, with no call to the auth
service:

1. Cookie name: ``__Host-openphotos.session_token``, or ``openphotos.session_token`` when
   ``OPENPHOTOS_COOKIE_SECURE=false``. Only the name for the current mode is read.
2. Cookie value: ``encodeURIComponent(token + "." + signature)``, where ``signature`` is
   standard base64 (with padding, 44 characters) of HMAC-SHA256 over the UTF-8 token, keyed
   with the UTF-8 bytes of ``BETTER_AUTH_SECRET``. This is how Better Auth (through
   ``better-call``'s ``serializeSignedCookie``) signs it. The signature is checked in constant
   time before any database access, so a token read from the database (or guessed) is useless
   without the secret.
3. Session row: ``sessions.token`` equals the token; ``expires_at`` is in the future (Better
   Auth slides it forward when the client calls ``/api/auth/get-session``); ``created_at`` is
   younger than ``session_max_days`` (absolute lifetime); ``impersonated_by`` is null.
4. User: not banned, or banned with ``ban_expires`` in the past (Better Auth lifts such a ban at
   the next sign-in).

FastAPI never writes sessions. The test vector in ``tests/auth/test_session_units.py`` is the
same one the auth service's tests check against Better Auth's own signing code.
"""

import base64
import hashlib
import hmac
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from urllib.parse import quote, unquote

from sqlalchemy import Select, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import InstrumentedAttribute

from openphotos.db.models import Library, Session, User
from openphotos.sharing.library import others_of

SECURE_COOKIE_NAME = "__Host-openphotos.session_token"
INSECURE_COOKIE_NAME = "openphotos.session_token"

_SIGNATURE_LENGTH = 44  # base64 of a 32-byte HMAC-SHA256, with one "=" of padding
_MAX_TOKEN_LENGTH = 256


def cookie_name(cookie_secure: bool) -> str:
    return SECURE_COOKIE_NAME if cookie_secure else INSECURE_COOKIE_NAME


def sign(token: str, secret: str) -> str:
    """The cookie value Better Auth sets for ``token`` (used by tests and tooling)."""
    digest = hmac.new(secret.encode(), token.encode(), hashlib.sha256).digest()
    signed = f"{token}.{base64.b64encode(digest).decode()}"
    # encodeURIComponent leaves A-Z a-z 0-9 - _ . ! ~ * ' ( ) unescaped.
    return quote(signed, safe="-_.!~*'()")


def unsign(cookie_value: str, secret: str) -> str | None:
    """The session token inside a signed cookie value, or None if the signature is not valid."""
    value = unquote(cookie_value) if "%" in cookie_value else cookie_value
    dot = value.rfind(".")
    if dot < 1:
        return None
    token, signature = value[:dot], value[dot + 1 :]
    if (
        len(token) > _MAX_TOKEN_LENGTH
        or not token.isascii()
        or len(signature) != _SIGNATURE_LENGTH
        or not signature.endswith("=")
    ):
        return None
    try:
        given = base64.b64decode(signature, validate=True)
    except ValueError:
        return None
    expected = hmac.new(secret.encode(), token.encode(), hashlib.sha256).digest()
    return token if hmac.compare_digest(given, expected) else None


@dataclass(frozen=True)
class Principal:
    user: User
    session: Session
    #: Their library, read along; ``None`` until it exists (``auth.library.ensure_library``).
    library_id: uuid.UUID | None = None
    #: The libraries of the others that they see in the shared library, read along too; ``None``:
    #: not read (``sharing.library.read_others``).
    others: tuple[uuid.UUID, ...] | None = None


def utcnow() -> datetime:
    return datetime.now(UTC)


def is_disabled(user: User, now: datetime) -> bool:
    return user.banned and (user.ban_expires is None or user.ban_expires > now)


def library_id_of(user_id: uuid.UUID | InstrumentedAttribute[uuid.UUID]) -> Select[uuid.UUID]:
    """A user's library: the oldest, should there ever be two."""
    return (
        select(Library.id).where(Library.owner_id == user_id).order_by(Library.created_at).limit(1)
    )


async def load_principal(
    db: AsyncSession, token: str, *, max_age: timedelta, now: datetime | None = None
) -> Principal | None:
    """The live session for ``token`` and its user, or None."""
    now = now or utcnow()
    row = (
        await db.execute(
            select(
                Session,
                User,
                library_id_of(Session.user_id).scalar_subquery(),
                others_of(Session.user_id),
            )
            .join(User, User.id == Session.user_id)
            .where(Session.token == token)
        )
    ).first()
    if row is None:
        return None
    session, user, library_id, others = row
    if (
        session.expires_at <= now
        or session.created_at + max_age <= now
        or session.impersonated_by is not None
        or is_disabled(user, now)
    ):
        return None
    return Principal(
        user=user, session=session, library_id=library_id, others=tuple(sorted(set(others or ())))
    )
