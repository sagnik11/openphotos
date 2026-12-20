"""Instance secrets sealed under ``K_secrets`` (design section 2.4).

::

    sealed = 0x01 ‖ MKID (8) ‖ nonce (12) ‖ AES-256-GCM(K_secrets, nonce, plaintext, AAD)
    AAD    = "OpenPhotos/v1/secret" ‖ 0x01 ‖ MKID ‖ instance_id (16) ‖ len(name) (u16) ‖ name
    name   = "storage_config.credentials:<storage_config.id>"

The name binds the sealed value to one column of one row, so it cannot be moved and still open.
"""

import struct
import uuid

from openphotos.crypto import _primitives as p
from openphotos.crypto.errors import FormatError
from openphotos.crypto.master import MKID_LEN, MasterKey

L_SECRET = b"OpenPhotos/v1/secret"
SECRET_BLOB_VERSION = 0x01
_MIN_SEALED_LEN = 1 + MKID_LEN + p.NONCE_LEN + p.TAG_LEN
_MAX_NAME_BYTES = 0xFFFF


def storage_credentials_name(storage_config_id: uuid.UUID) -> str:
    """The secret name for ``storage_config.credentials_enc`` of one row."""
    return f"storage_config.credentials:{storage_config_id}"


def _aad(prefix: bytes, instance_id: uuid.UUID, name: str) -> bytes:
    encoded = name.encode("utf-8")
    if not encoded or len(encoded) > _MAX_NAME_BYTES:
        raise ValueError("secret name must be 1 to 65535 bytes of UTF-8")
    return L_SECRET + prefix + instance_id.bytes + struct.pack(">H", len(encoded)) + encoded


def seal_secret(master: MasterKey, plaintext: bytes, *, instance_id: uuid.UUID, name: str) -> bytes:
    """Seal ``plaintext`` for ``(instance_id, name)`` with a fresh random nonce."""
    prefix = bytes([SECRET_BLOB_VERSION]) + master.key_id
    aad = _aad(prefix, instance_id, name)
    nonce = p.random_bytes(p.NONCE_LEN)
    return prefix + nonce + p.aes_gcm(master.k_secrets).encrypt(nonce, plaintext, aad)


def open_secret(master: MasterKey, blob: bytes, *, instance_id: uuid.UUID, name: str) -> bytes:
    """Open a sealed secret. ``FormatError`` for structure or another master key's MKID,
    ``AuthError`` for a failed tag (wrong name, instance or key, or modified bytes)."""
    if len(blob) < _MIN_SEALED_LEN or blob[0] != SECRET_BLOB_VERSION:
        raise FormatError("sealed secret: bad length or version")
    if blob[1 : 1 + MKID_LEN] != master.key_id:
        raise FormatError("sealed secret was made with a different master key")
    prefix = blob[: 1 + MKID_LEN]
    nonce = blob[1 + MKID_LEN : 1 + MKID_LEN + p.NONCE_LEN]
    return p.gcm_open(
        p.aes_gcm(master.k_secrets),
        nonce,
        blob[1 + MKID_LEN + p.NONCE_LEN :],
        _aad(prefix, instance_id, name),
        "sealed secret",
    )
