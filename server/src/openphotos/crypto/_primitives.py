"""The only primitives this package uses: AES-256-GCM, HKDF-SHA256 (``cryptography``), SHA-256.

Nothing cryptographic is implemented here. These wrappers exist so that:

* every random key and nonce comes from one function, ``random_bytes`` (``os.urandom``). Tests
  replace it to reproduce the fixed test vectors; production code has no way to pass a nonce or a
  data key in, so a nonce cannot be reused by a caller's mistake;
* a failed tag becomes ``AuthError`` without chaining the ``cryptography`` exception.
"""

import os

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from openphotos.crypto.errors import AuthError

KEY_LEN = 32  # AES-256
NONCE_LEN = 12  # GCM nonce
TAG_LEN = 16  # GCM tag


def random_bytes(n: int) -> bytes:
    """Cryptographically secure random bytes. The single source of keys and nonces."""
    return os.urandom(n)


def hkdf_sha256(ikm: bytes, info: bytes, length: int = KEY_LEN) -> bytes:
    """HKDF-SHA256 with an empty salt (RFC 5869 treats it as HashLen zero bytes)."""
    return HKDF(algorithm=hashes.SHA256(), length=length, salt=None, info=info).derive(ikm)


def aes_gcm(key: bytes) -> AESGCM:
    if len(key) != KEY_LEN:
        raise ValueError("AES-256-GCM needs a 32-byte key")
    return AESGCM(key)


def gcm_open(cipher: AESGCM, nonce: bytes, data: bytes, aad: bytes, what: str) -> bytes:
    """Decrypt and verify, or raise ``AuthError(what ...)``. ``what`` must not contain secrets."""
    try:
        return cipher.decrypt(nonce, data, aad)
    except InvalidTag:
        raise AuthError(f"{what} failed authentication") from None
