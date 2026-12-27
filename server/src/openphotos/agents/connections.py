"""Connections: a person, an app and what the app may do. Each is a row of ``oauth_consents``,
which the auth service writes when the person says yes (``auth/src/connect.ts``).

The row is read with every request, so when it goes, the access goes, whatever tokens are still
about. It goes with "Disconnect" (here), with a new password and when the account is disabled (the
auth service), and it counts for nothing once nobody has used it for ``UNUSED``.

There is no job that cleans up, because a job would wake a server that sleeps: ``touch`` does it, at
most once an hour, while a connection is in use.
"""

import json
import unicodedata
import uuid
from collections import OrderedDict
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from urllib.parse import urlsplit

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from sqlalchemy import ColumnElement, DateTime, bindparam, func, literal_column, select, text
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.ext.asyncio import AsyncSession

from openphotos.agents import tokens
from openphotos.agents.tokens import BadToken, Claims
from openphotos.auth.session import is_disabled, library_id_of
from openphotos.config import Settings
from openphotos.db.models import Jwks, OauthClient, OauthConsent, Setting, User
from openphotos.sharing.library import others_of

#: The owner's switch in ``settings``. No row means on. The auth service reads the same key.
SETTING = "agents"
#: A connection that nobody has used for this long has ended (``REFRESH_SECONDS`` in connect.ts).
UNUSED = timedelta(days=60)
#: ``last_used_at`` is written this often at most.
TOUCH_EVERY = timedelta(hours=1)

#: The apps this server knows by name (``KNOWN_CLIENTS`` in connect.ts).
KNOWN_CLIENTS = frozenset(
    {
        "https://claude.ai/oauth/mcp-oauth-client-metadata",
        "https://claude.ai/oauth/claude-code-client-metadata",
    }
)
_LOOPBACK = frozenset({"localhost", "127.0.0.1", "::1"})


def available(settings: Settings) -> bool:
    """The operator's switch. Tokens must not cross a network in the clear, so without HTTPS there
    is no connection either, except on this very computer (``agents`` in auth/src/config.ts)."""
    url = urlsplit(settings.public_url)
    return settings.agents == "on" and (url.scheme == "https" or url.hostname in _LOOPBACK)


def switched_on() -> ColumnElement[bool]:
    """The owner's switch."""
    return ~(
        select(Setting.key)
        .where(Setting.key == SETTING, Setting.value == literal_column("'false'::jsonb"))
        .exists()
    )


@dataclass(frozen=True)
class Caller:
    """Who is asking, through which connection, and what it may do."""

    connection_id: uuid.UUID
    user_id: uuid.UUID
    display_name: str
    library_id: uuid.UUID | None
    client_id: str
    scopes: frozenset[str]
    last_used_at: datetime | None
    others: tuple[uuid.UUID, ...] = ()  # ``LibraryRef.others``


class KeyCache:
    """The public keys that were seen in the database, so that a forged token costs no query."""

    MAX = 8

    def __init__(self) -> None:
        self._keys: OrderedDict[uuid.UUID, Ed25519PublicKey] = OrderedDict()

    def get(self, key_id: uuid.UUID) -> Ed25519PublicKey | None:
        return self._keys.get(key_id)

    def put(self, key_id: uuid.UUID, key: Ed25519PublicKey) -> None:
        self._keys[key_id] = key
        while len(self._keys) > self.MAX:
            self._keys.popitem(last=False)

    def forget(self, key_id: uuid.UUID) -> None:
        self._keys.pop(key_id, None)


def used_at() -> ColumnElement[datetime]:
    return func.greatest(OauthConsent.updated_at, OauthConsent.last_used_at)


def scopes_of(value: Any) -> frozenset[str]:
    """The ``scopes`` column: a list, or the same as text."""
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            value = value.split()
    if not isinstance(value, list):
        return frozenset()
    return frozenset(s for s in value if isinstance(s, str))


async def caller_of(db: AsyncSession, claims: Claims, keys: KeyCache, *, now: datetime) -> Caller:
    """The person and the connection behind a token, or ``BadToken``. One statement.

    The signature is always verified here, with the key as it is in the database. That a key is
    in ``keys`` says nothing about this token: another request may have put it there meanwhile."""
    row = (
        await db.execute(
            select(
                OauthConsent.id,
                OauthConsent.scopes,
                OauthConsent.created_at,
                OauthConsent.last_used_at,
                used_at().label("used_at"),
                User,
                library_id_of(User.id).scalar_subquery().label("library_id"),
                others_of(User.id).label("others"),
                select(Jwks.public_key)
                .where(Jwks.id == claims.key_id)
                .scalar_subquery()
                .label("public_key"),
            )
            .join(User, User.id == OauthConsent.user_id)
            .where(
                OauthConsent.user_id == claims.user_id,
                OauthConsent.client_id == claims.client_id,
                switched_on(),
            )
        )
    ).first()
    if row is None:
        raise BadToken("not connected")
    if row.public_key is None:
        keys.forget(claims.key_id)
        raise BadToken("unknown key")
    key = tokens.public_key(row.public_key)
    tokens.verify(claims, key)
    keys.put(claims.key_id, key)
    # A token of an earlier connection of the same app. Token times are whole seconds.
    if claims.issued_at < row.created_at.replace(microsecond=0):
        raise BadToken("older than the connection")
    if row.used_at + UNUSED <= now:
        raise BadToken("unused for too long")
    if is_disabled(row.User, now):
        raise BadToken("disabled")
    return Caller(
        connection_id=row.id,
        user_id=row.User.id,
        display_name=row.User.display_name,
        library_id=row.library_id,
        client_id=claims.client_id,
        scopes=claims.scopes & scopes_of(row.scopes),
        last_used_at=row.last_used_at,
        others=tuple(sorted(set(row.others or ()))),
    )


_TOUCH = text(
    """
WITH used AS (
    UPDATE oauth_consents SET last_used_at = :now WHERE id = :connection RETURNING id
), rotated AS (
    DELETE FROM oauth_refresh_tokens
    WHERE rotated_at < :now - interval '7 days' OR expires_at < :now - interval '7 days'
), replays AS (
    UPDATE oauth_refresh_tokens SET rotation_replay_response = NULL
    WHERE rotation_replay_response IS NOT NULL AND rotation_replay_expires_at < :now
      AND rotated_at >= :now - interval '7 days'
), links AS (
    DELETE FROM agent_links WHERE expires_at < :now
), access AS (
    DELETE FROM oauth_access_tokens WHERE expires_at < :now
), unused AS (
    DELETE FROM oauth_consents
    WHERE GREATEST(updated_at, last_used_at) < :now - interval '60 days' AND id <> :connection
)
DELETE FROM oauth_clients c
WHERE GREATEST(c.created_at, c.updated_at) < :now - interval '60 days'
  AND NOT EXISTS (SELECT 1 FROM oauth_consents o WHERE o.client_id = c.client_id)
"""
).bindparams(
    bindparam("connection", type_=UUID(as_uuid=True)),
    bindparam("now", type_=DateTime(timezone=True)),
)


def plain_name(name: str | None) -> str | None:
    """A name an app gives itself, fit to be shown (``plainName`` in connect.ts)."""
    kept = "".join(" " if unicodedata.category(c)[0] in "CZ" else c for c in name or "")
    plain = " ".join(kept.split())
    return (plain if len(plain) <= 60 else plain[:60] + "\u2026") or None


def touch_due(caller: Caller, now: datetime) -> bool:
    return caller.last_used_at is None or caller.last_used_at + TOUCH_EVERY <= now


async def touch(db: AsyncSession, connection_id: uuid.UUID, now: datetime) -> None:
    """Notes that the connection is in use, and removes what has run out on the whole server."""
    await db.execute(_TOUCH, {"connection": connection_id, "now": now})
    await db.commit()


@dataclass(frozen=True)
class Connection:
    """A connection as its owner sees it."""

    id: uuid.UUID
    client_id: str
    name: str | None
    scopes: frozenset[str]
    connected_at: datetime
    last_used_at: datetime | None

    @property
    def site(self) -> str:
        """Who describes the app: the host of its description."""
        return urlsplit(self.client_id).netloc or self.client_id

    @property
    def known(self) -> bool:
        return self.client_id in KNOWN_CLIENTS


async def switch_and_connections(
    db: AsyncSession, user_id: uuid.UUID, now: datetime
) -> tuple[bool, list[Connection]]:
    """The owner's switch, and the connections of a person, the newest first. One statement."""
    rows = await db.execute(
        select(
            switched_on().label("on"),
            OauthConsent.id,
            OauthConsent.client_id,
            OauthClient.name,
            OauthConsent.scopes,
            OauthConsent.created_at,
            OauthConsent.last_used_at,
        )
        .select_from(User)
        .outerjoin(OauthConsent, (OauthConsent.user_id == User.id) & (used_at() > now - UNUSED))
        .outerjoin(OauthClient, OauthClient.client_id == OauthConsent.client_id)
        .where(User.id == user_id)
        .order_by(OauthConsent.created_at.desc(), OauthConsent.id)
    )
    found = rows.all()
    return bool(found and found[0].on), [
        Connection(
            id=r.id,
            client_id=r.client_id,
            name=r.name,
            scopes=scopes_of(r.scopes),
            connected_at=r.created_at,
            last_used_at=r.last_used_at,
        )
        for r in found
        if r.id is not None
    ]


# A code that was given out and not used yet goes too: it would still make tokens. They would open
# nothing without the row, but would do so again when the person connects the same app once more.
_DISCONNECT = text(
    """
WITH gone AS (
    DELETE FROM oauth_consents WHERE id = :connection AND user_id = :user
    RETURNING client_id, user_id
), codes AS (
    DELETE FROM verifications v USING gone g
    WHERE v.value LIKE '{"type":"authorization_code"%'
      AND strpos(v.value, '"userId":"' || g.user_id || '"') > 0
      AND strpos(v.value, to_json(g.client_id)::text) > 0
), access AS (
    DELETE FROM oauth_access_tokens t USING gone g
    WHERE t.user_id = g.user_id AND t.client_id = g.client_id
), refresh AS (
    DELETE FROM oauth_refresh_tokens t USING gone g
    WHERE t.user_id = g.user_id AND t.client_id = g.client_id
)
SELECT client_id FROM gone
"""
).bindparams(
    bindparam("connection", type_=UUID(as_uuid=True)), bindparam("user", type_=UUID(as_uuid=True))
)


async def disconnect(db: AsyncSession, user_id: uuid.UUID, connection_id: uuid.UUID) -> str | None:
    """Ends one of the person's own connections, at once. Returns the app; None: no such one."""
    return await db.scalar(_DISCONNECT, {"connection": connection_id, "user": user_id})
