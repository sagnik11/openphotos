"""Vectors of pictures and faces, and the text in photos, sealed for a database column (design
section 2.6).

::

    sealed = 0x01 ‖ version (u32) ‖ nonce (12) ‖ AES-256-GCM(K_vectors, nonce, vector, AAD)
    K_vectors = HKDF-SHA256(library key, salt = empty, info = "OpenPhotos/v1/vector-key")
    AAD    = "OpenPhotos/v1/vector" ‖ 0x01 ‖ version ‖ library_id (16) ‖ kind (1) ‖ row_id (16)
             ‖ part (1) ‖ len(model) (u16) ‖ model (UTF-8)

A vector can be turned back into something like the picture, and one of a face is biometric data, so
the database never sees it. The key is used for nothing else, and the row is part of what is
authenticated: a value moved to another photo, face, library, part or model does not open.

``version`` says which library key it was sealed with, so a new library key changes nothing for the
rows that exist. A new master key only wraps the library keys anew.

The bytes of the vector itself (float16, little endian) are the business of ``openphotos.ml``.
The text in a photo is sealed in the same way, as a kind of its own, in place of a vector (UTF-8,
a line each).
"""

import struct
import uuid
from collections.abc import Mapping
from enum import IntEnum

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from openphotos.crypto import _primitives as p
from openphotos.crypto.errors import FormatError
from openphotos.crypto.keks import Kek, KekKind

L_VECTOR_KEY = b"OpenPhotos/v1/vector-key"
L_VECTOR = b"OpenPhotos/v1/vector"
VECTOR_BLOB_VERSION = 0x01
_PREFIX = struct.Struct(">BI")
OVERHEAD = _PREFIX.size + p.NONCE_LEN + p.TAG_LEN  # 33 bytes more than the vector


class VectorKind(IntEnum):
    ASSET = 0x01  # row id = asset id, part = the frame of a video (0 for a photo)
    FACE = 0x02  # row id = face id, part = 0
    TEXT = 0x03  # row id = asset id, part = 0


def key_version(sealed: bytes) -> int:
    """The library-key version that opens ``sealed``. Not authenticated until it is opened."""
    if len(sealed) <= OVERHEAD or sealed[0] != VECTOR_BLOB_VERSION:
        raise FormatError("sealed vector: bad length or version")
    return int(_PREFIX.unpack_from(sealed)[1])


class VectorSealer:
    """Seals and opens the vectors of one library. ``keks``: its keys by version; new values are
    sealed with ``active``."""

    def __init__(self, active: Kek, keks: Mapping[int, Kek] | None = None) -> None:
        self._library_id = active.owner_id
        self._active = active.version
        self._ciphers: dict[int, AESGCM] = {}
        for kek in {**(keks or {}), active.version: active}.values():
            if kek.kind is not KekKind.LIBRARY or kek.owner_id != self._library_id:
                raise ValueError("vectors are sealed with the keys of their own library")
            self._ciphers[kek.version] = p.aes_gcm(p.hkdf_sha256(kek.key, L_VECTOR_KEY))

    @property
    def library_id(self) -> uuid.UUID:
        return self._library_id

    def knows(self, version: int) -> bool:
        return version in self._ciphers

    def _aad(
        self, prefix: bytes, kind: VectorKind, row_id: uuid.UUID, part: int, model: str
    ) -> bytes:
        name = model.encode()
        return b"".join(
            (
                L_VECTOR,
                prefix,
                self._library_id.bytes,
                bytes((kind,)),
                row_id.bytes,
                bytes((part,)),
                struct.pack(">H", len(name)),
                name,
            )
        )

    def seal(
        self, vector: bytes, *, kind: VectorKind, row_id: uuid.UUID, model: str, part: int = 0
    ) -> bytes:
        if not vector:
            raise ValueError("an empty vector")
        prefix = _PREFIX.pack(VECTOR_BLOB_VERSION, self._active)
        nonce = p.random_bytes(p.NONCE_LEN)
        aad = self._aad(prefix, kind, row_id, part, model)
        return prefix + nonce + self._ciphers[self._active].encrypt(nonce, vector, aad)

    def open(
        self, sealed: bytes, *, kind: VectorKind, row_id: uuid.UUID, model: str, part: int = 0
    ) -> bytes:
        """``FormatError`` for structure or a key version this sealer was not given, ``AuthError``
        for another row, model or key, or modified bytes."""
        version = key_version(sealed)
        cipher = self._ciphers.get(version)
        if cipher is None:
            raise FormatError(f"sealed vector: library key version {version} is not loaded")
        head = _PREFIX.size
        return p.gcm_open(
            cipher,
            sealed[head : head + p.NONCE_LEN],
            sealed[head + p.NONCE_LEN :],
            self._aad(sealed[:head], kind, row_id, part, model),
            "sealed vector",
        )
