"""Encryption at rest: envelope encryption and the OPHE v1 object format (OP-018).

The specification is docs/design/encryption.md (draft, not yet independently reviewed). This is
encryption at rest, not end-to-end encryption: the server holds every key.

Modules:

* ``master``: the master key, its subkeys (``K_wrap``, ``K_secrets``, MKID), the recovery-kit
  string and loading from ``OPENPHOTOS_MASTER_KEY_FILE`` / ``OPENPHOTOS_MASTER_KEY``.
* ``keks``: library keys and the system key, wrapped under ``K_wrap``.
* ``sealed``: instance secrets (bucket credentials) sealed under ``K_secrets``.
* ``vectors``: vectors of pictures and faces, sealed under a key derived from the library key.
* ``ophe``: the object format: header, payload key, STREAM nonces, chunked AES-256-GCM, full and
  range decryption.
* ``store``: ``EncryptedStore``, an ``ObjectStore`` wrapper for put, get and range reads.

Only AES-256-GCM, HKDF-SHA256 (from ``cryptography``) and SHA-256 are used.
"""

from openphotos.crypto.errors import AuthError, CryptoError, FormatError, MasterKeyError
from openphotos.crypto.keks import Kek, KekKind, unwrap_kek, wrap_kek
from openphotos.crypto.master import MasterKey, kit_decode, kit_encode, load_master_key
from openphotos.crypto.ophe import (
    Expect,
    Header,
    ObjectEncryptor,
    OpenedObject,
    RangePlan,
    Role,
    decrypt_object,
    decrypt_stream,
    plan_range,
)
from openphotos.crypto.sealed import open_secret, seal_secret, storage_credentials_name
from openphotos.crypto.store import EncryptedObject, EncryptedStore
from openphotos.crypto.vectors import VectorKind, VectorSealer

__all__ = [
    "AuthError",
    "CryptoError",
    "EncryptedObject",
    "EncryptedStore",
    "Expect",
    "FormatError",
    "Header",
    "Kek",
    "KekKind",
    "MasterKey",
    "MasterKeyError",
    "ObjectEncryptor",
    "OpenedObject",
    "RangePlan",
    "Role",
    "VectorKind",
    "VectorSealer",
    "decrypt_object",
    "decrypt_stream",
    "kit_decode",
    "kit_encode",
    "load_master_key",
    "open_secret",
    "plan_range",
    "seal_secret",
    "storage_credentials_name",
    "unwrap_kek",
    "wrap_kek",
]
