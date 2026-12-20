"""Random tokens for sessions, invites, reset links and first-run setup.

Tokens are 256 bits from ``secrets`` encoded as URL-safe base64 (43 characters). The database
stores only ``SHA-256(token)``: the tokens are high-entropy, so a fast hash is enough to make a
leaked table useless for signing in, and lookups stay indexable. Secrets that are compared
rather than looked up (the setup token) use ``hmac.compare_digest``.
"""

import hashlib
import hmac
import secrets

TOKEN_BYTES = 32  # 256 bits
_MIN_TOKEN_LENGTH = 16
_MAX_TOKEN_LENGTH = 128


def new_token() -> str:
    return secrets.token_urlsafe(TOKEN_BYTES)


def hash_token(token: str) -> bytes:
    return hashlib.sha256(token.encode("utf-8")).digest()


def plausible_token(token: str) -> bool:
    """Cheap shape check before any database work (also bounds the input size)."""
    return _MIN_TOKEN_LENGTH <= len(token) <= _MAX_TOKEN_LENGTH and token.isascii()


def tokens_equal(expected: str, given: str) -> bool:
    """Constant-time comparison that does not leak the length of ``expected``."""
    return hmac.compare_digest(hash_token(expected), hash_token(given))


def fingerprint(value: str) -> str:
    """Stable, non-reversible key for throttling rows (accounts and addresses)."""
    return hashlib.sha256(value.encode("utf-8")).hexdigest()
