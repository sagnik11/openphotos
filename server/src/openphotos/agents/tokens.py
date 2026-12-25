"""The access tokens of the auth service: JWTs that it signs (EdDSA, Ed25519) for ``/mcp``.

``read`` looks at what a token says and refuses all that is not for us, without a key and without
the database. ``verify`` checks the signature. Neither is enough alone, and even both do not say
that the connection is still there: ``connections.caller_of`` does.
"""

import base64
import binascii
import json
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

MAX_LENGTH = 4096
#: Longer than the auth service gives (15 minutes, ``connect.ts``): such a token is not one of its.
MAX_LIFETIME = timedelta(minutes=20)
CLOCK_SKEW = timedelta(seconds=30)
_TYPE = "at+jwt"


class BadToken(Exception):
    """Not a token for this door. The reason is for the log, never for the caller."""


@dataclass(frozen=True)
class Claims:
    key_id: uuid.UUID
    user_id: uuid.UUID
    client_id: str
    scopes: frozenset[str]
    issued_at: datetime
    signed: bytes
    signature: bytes


def issuer(public_url: str) -> str:
    return f"{public_url}/api/auth"


def audience(public_url: str) -> str:
    """The address of the MCP server, which is also its name in OAuth (RFC 8707)."""
    return f"{public_url}/mcp"


def read(token: str, public_url: str, now: datetime) -> Claims:
    if len(token) > MAX_LENGTH or not token.isascii():
        raise BadToken("shape")
    parts = token.split(".")
    if len(parts) != 3:
        raise BadToken("shape")
    header, claims = _object(parts[0]), _object(parts[1])
    if header.get("alg") != "EdDSA" or str(header.get("typ", "")).lower() != _TYPE:
        raise BadToken("type")
    if "crit" in header:
        raise BadToken("crit")
    if claims.get("iss") != issuer(public_url):
        raise BadToken("issuer")
    if claims.get("aud") not in (audience(public_url), [audience(public_url)]):
        raise BadToken("audience")
    issued, expires = _time(claims, "iat"), _time(claims, "exp")
    if expires <= now:
        raise BadToken("expired")
    if issued > now + CLOCK_SKEW or expires - issued > MAX_LIFETIME:
        raise BadToken("times")
    client_id, scope = claims.get("client_id"), claims.get("scope")
    if not isinstance(client_id, str) or not client_id or not isinstance(scope, str):
        raise BadToken("claims")
    return Claims(
        key_id=_uuid(header.get("kid")),
        user_id=_uuid(claims.get("sub")),
        client_id=client_id,
        scopes=frozenset(scope.split()),
        issued_at=issued,
        signed=f"{parts[0]}.{parts[1]}".encode(),
        signature=_bytes(parts[2]),
    )


def verify(claims: Claims, key: Ed25519PublicKey) -> None:
    try:
        key.verify(claims.signature, claims.signed)
    except InvalidSignature:
        raise BadToken("signature") from None


def public_key(jwk: str) -> Ed25519PublicKey:
    """``jwks.public_key``: a JWK as JSON."""
    found = _json(jwk)
    if found.get("kty") != "OKP" or found.get("crv") != "Ed25519":
        raise BadToken("key type")
    try:
        return Ed25519PublicKey.from_public_bytes(_bytes(found.get("x")))
    except ValueError:
        raise BadToken("key") from None


def _bytes(value: Any) -> bytes:
    if not isinstance(value, str):
        raise BadToken("encoding")
    try:
        return base64.b64decode(value + "=" * (-len(value) % 4), altchars=b"-_", validate=True)
    except (binascii.Error, ValueError):
        raise BadToken("encoding") from None


def _json(value: str | bytes) -> dict[str, Any]:
    try:
        found = json.loads(value)
    except (ValueError, RecursionError):
        raise BadToken("json") from None
    if not isinstance(found, dict):
        raise BadToken("json")
    return found


def _object(part: str) -> dict[str, Any]:
    return _json(_bytes(part))


def _uuid(value: Any) -> uuid.UUID:
    try:
        return uuid.UUID(value)
    except (TypeError, ValueError, AttributeError):
        raise BadToken("id") from None


def _time(claims: dict[str, Any], name: str) -> datetime:
    value = claims.get(name)
    if isinstance(value, bool) or not isinstance(value, int):
        raise BadToken("times")
    try:
        return datetime.fromtimestamp(value, UTC)
    except (OverflowError, OSError, ValueError):
        raise BadToken("times") from None
