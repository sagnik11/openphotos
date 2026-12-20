"""Shared inputs for the crypto tests: the design's fixed test inputs and small helpers.

The fixed inputs mirror docs/design/encryption.md section 9.1. Nothing here imports the
reference model (docs/design/encryption-vectors/oph_vectors.py): every value under test is
produced by ``openphotos.crypto``.
"""

import contextlib
import hashlib
import json
import random
import uuid
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from typing import Any
from unittest import mock

from anyio.lowlevel import checkpoint

from openphotos.crypto import _primitives
from openphotos.crypto.keks import Kek, KekKind
from openphotos.crypto.ophe import Expect, ObjectEncryptor, Role

REPO_ROOT = Path(__file__).resolve().parents[3]
VECTORS_PATH = REPO_ROOT / "docs" / "design" / "encryption-vectors" / "vectors.json"

MASTER_KEY = bytes(range(32))
INSTANCE_ID = uuid.UUID("01940000-0000-7000-8000-000000000001")
LIBRARY_ID = uuid.UUID("01940000-0000-7000-8000-0000000000a1")
OTHER_LIBRARY_ID = uuid.UUID("01940000-0000-7000-8000-0000000000a2")
LK1 = bytes(range(0xA0, 0xC0))
LK2 = bytes(range(0xC0, 0xE0))
SK1 = bytes(range(0xE0, 0x100))
KEK_WRAP_NONCE = bytes(range(0x10, 0x1C))
SECRET_NONCE = bytes(range(0x20, 0x2C))
STORAGE_CONFIG_ID = uuid.UUID("01940000-0000-7000-8000-0000000000c1")
CREDENTIALS_JSON = (
    b'{"access_key_id":"AKIAEXAMPLEEXAMPLE","secret_access_key":"example/not-a-real-secret"}'
)
C64 = 1 << 16


def load_vectors() -> dict[str, Any]:
    return json.loads(VECTORS_PATH.read_text(encoding="utf-8"))


def obj_id(n: int) -> uuid.UUID:
    return uuid.UUID(f"01940000-0000-7000-8000-{n:012x}")


def dek_for(n: int) -> bytes:
    return hashlib.sha256(b"test DEK %d" % n).digest()


def wrap_nonce_for(n: int) -> bytes:
    return hashlib.sha256(b"test wrap nonce %d" % n).digest()[:12]


def pattern(length: int) -> bytes:
    return bytes(i % 251 for i in range(length))


def payload(size: int, seed: int = 0) -> bytes:
    return random.Random(seed).randbytes(size)  # noqa: S311 - test data


def lk(version: int = 1, key: bytes = LK1, owner: uuid.UUID = LIBRARY_ID) -> Kek:
    return Kek(KekKind.LIBRARY, owner, version, key)


@contextlib.contextmanager
def fixed_random(by_length: dict[int, bytes]) -> Iterator[None]:
    """Replace the package's single randomness source with fixed values, chosen by length."""

    def fake(n: int) -> bytes:
        value = by_length[n]
        assert len(value) == n
        return value

    with mock.patch.object(_primitives, "random_bytes", fake):
        yield


def encryptor(
    n: int,
    role: Role,
    *,
    kek: Kek | None = None,
    log2_chunk: int = 16,
    dek_n: int | None = None,
) -> ObjectEncryptor:
    """An encryptor for test object ``n`` with the design's deterministic DEK and wrap nonce."""
    m = n if dek_n is None else dek_n
    with fixed_random({32: dek_for(m), 12: wrap_nonce_for(m)}):
        return ObjectEncryptor(kek or lk(), role=role, object_id=obj_id(n), log2_chunk=log2_chunk)


def build(n: int, role: Role, plaintext: bytes, **kw: Any) -> tuple[bytes, bytes]:
    """``(header, whole object)`` for test object ``n``."""
    enc = encryptor(n, role, **kw)
    return enc.header_bytes, enc.encrypt_bytes(plaintext)


def expect(n: int, role: Role, kek: Kek | None = None) -> Expect:
    return Expect.for_kek(kek or lk(), role=role, object_id=obj_id(n))


async def stream_of(data: bytes, chunk: int = 64 * 1024) -> AsyncIterator[bytes]:
    for i in range(0, len(data), chunk):
        yield data[i : i + chunk]
        await checkpoint()


async def collect(stream: AsyncIterator[bytes]) -> bytes:
    return b"".join([piece async for piece in stream])


def flip(data: bytes, index: int) -> bytes:
    out = bytearray(data)
    out[index] ^= 0x01
    return bytes(out)
