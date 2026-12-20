"""Key-encryption keys (library keys and the system key) and their wrapping under ``K_wrap``.

Design section 2.2::

    wrapped_kek = 0x01 ‖ MKID (8) ‖ nonce (12) ‖ AES-256-GCM(K_wrap, nonce, KEK, AAD) (32 + 16)
    AAD         = "OpenPhotos/v1/kek-wrap" ‖ 0x01 ‖ MKID ‖ instance_id (16) ‖ kind (1)
                  ‖ owner_id (16) ‖ version (u32)

Storing the wrapped keys (``library_keys``, ``system_keys`` and the bucket ``keys/`` envelopes),
creating them and rotating them is OP-019.
"""

import struct
import uuid
from enum import IntEnum

from openphotos.crypto import _primitives as p
from openphotos.crypto.errors import FormatError
from openphotos.crypto.master import MKID_LEN, MasterKey

L_KEK_WRAP = b"OpenPhotos/v1/kek-wrap"
WRAPPED_KEY_VERSION = 0x01
WRAPPED_KEK_LEN = 1 + MKID_LEN + p.NONCE_LEN + p.KEY_LEN + p.TAG_LEN  # 69
MAX_KEK_VERSION = 0xFFFFFFFF


class KekKind(IntEnum):
    """Header byte 44 and the ``kind`` in the KEK-wrap AAD."""

    LIBRARY = 0x01  # owner id = library id
    SYSTEM = 0x02  # owner id = instance id (database backups)


def check_kek_version(version: int) -> int:
    if not 1 <= version <= MAX_KEK_VERSION:
        raise ValueError("key version must be between 1 and 2^32 - 1")
    return version


class Kek:
    """An unwrapped library key or system key, identified by ``(kind, owner_id, version)``.

    ``repr`` shows the identity only, never key bytes.
    """

    __slots__ = ("_key", "kind", "owner_id", "version")

    def __init__(self, kind: KekKind, owner_id: uuid.UUID, version: int, key: bytes) -> None:
        if len(key) != p.KEY_LEN:
            raise ValueError("a key-encryption key must be 32 bytes")
        self.kind = KekKind(kind)
        self.owner_id = owner_id
        self.version = check_kek_version(version)
        self._key = bytes(key)

    @classmethod
    def generate(cls, kind: KekKind, owner_id: uuid.UUID, version: int) -> "Kek":
        """A new random key (``os.urandom``)."""
        return cls(kind, owner_id, version, p.random_bytes(p.KEY_LEN))

    @property
    def key(self) -> bytes:
        """The raw key. Key material: never log it."""
        return self._key

    def __repr__(self) -> str:
        return f"Kek(kind={self.kind.name.lower()}, owner={self.owner_id}, version={self.version})"

    __str__ = __repr__

    def __reduce__(self) -> str | tuple[object, ...]:
        raise TypeError("Kek cannot be pickled")


def _check_owner(kind: KekKind, owner_id: uuid.UUID, instance_id: uuid.UUID) -> None:
    if kind is KekKind.SYSTEM and owner_id != instance_id:
        raise ValueError("the owner of the system key is the instance id")


def _aad(
    prefix: bytes, instance_id: uuid.UUID, kind: KekKind, owner_id: uuid.UUID, version: int
) -> bytes:
    return (
        L_KEK_WRAP
        + prefix
        + instance_id.bytes
        + bytes([kind])
        + owner_id.bytes
        + struct.pack(">I", version)
    )


def wrap_kek(master: MasterKey, kek: Kek, *, instance_id: uuid.UUID) -> bytes:
    """Wrap ``kek`` under the master key's ``K_wrap`` with a fresh random nonce. 69 bytes."""
    _check_owner(kek.kind, kek.owner_id, instance_id)
    prefix = bytes([WRAPPED_KEY_VERSION]) + master.key_id
    nonce = p.random_bytes(p.NONCE_LEN)
    aad = _aad(prefix, instance_id, kek.kind, kek.owner_id, kek.version)
    return prefix + nonce + p.aes_gcm(master.k_wrap).encrypt(nonce, kek.key, aad)


def unwrap_kek(
    master: MasterKey,
    blob: bytes,
    *,
    instance_id: uuid.UUID,
    kind: KekKind,
    owner_id: uuid.UUID,
    version: int,
) -> Kek:
    """Unwrap a key wrapped by ``wrap_kek`` for exactly this ``(instance, kind, owner, version)``.

    ``FormatError`` for a bad length or version byte, or a blob made under another master key
    (its MKID differs); ``AuthError`` if the tag fails (wrong key, wrong identity, modified bytes).
    """
    kind = KekKind(kind)
    check_kek_version(version)
    _check_owner(kind, owner_id, instance_id)
    if len(blob) != WRAPPED_KEK_LEN or blob[0] != WRAPPED_KEY_VERSION:
        raise FormatError("wrapped key: bad length or version")
    if blob[1 : 1 + MKID_LEN] != master.key_id:
        raise FormatError("wrapped key was made with a different master key")
    prefix = blob[: 1 + MKID_LEN]
    nonce = blob[1 + MKID_LEN : 1 + MKID_LEN + p.NONCE_LEN]
    aad = _aad(prefix, instance_id, kind, owner_id, version)
    key = p.gcm_open(
        p.aes_gcm(master.k_wrap), nonce, blob[1 + MKID_LEN + p.NONCE_LEN :], aad, "wrapped key"
    )
    return Kek(kind, owner_id, version, key)
