"""Typed crypto errors (docs/design/encryption.md sections 3.4 and 5.3).

Two classes matter for callers, as in the design's negative-test table:

* ``FormatError``: the bytes are structurally wrong (bad magic, unknown field, non-canonical
  chunking, truncated input, a header that is not the object that was asked for). Raised before
  any key is touched wherever the check allows it.
* ``AuthError``: a GCM tag did not verify (wrong key, wrong associated data, modified bytes).

Messages carry ids, versions, indexes and lengths only. They never contain key bytes, plaintext,
ciphertext or kit strings, and exceptions from ``cryptography`` are not chained.
"""

from typing import Literal

MasterKeyErrorCode = Literal[
    "master_key_missing",
    "master_key_damaged",
    "master_key_conflict",
    "master_key_permissions",
    "next_key_damaged",
]


class CryptoError(Exception):
    """Base class for every error raised by ``openphotos.crypto``."""


class FormatError(CryptoError, ValueError):
    """Structural problem: wrong magic, unknown field, non-canonical chunking, mismatch."""


class AuthError(CryptoError):
    """A GCM tag did not verify: wrong key, wrong associated data, or modified bytes."""


class MasterKeyError(CryptoError):
    """The master key could not be loaded. ``code`` is machine-readable (design section 5.3)."""

    def __init__(self, code: MasterKeyErrorCode, message: str) -> None:
        super().__init__(message)
        self.code: MasterKeyErrorCode = code
