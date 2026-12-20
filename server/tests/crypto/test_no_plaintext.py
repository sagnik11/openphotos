"""No plaintext reaches the bucket (unit-level form of design section 9.3).

Known plaintext goes through ``EncryptedStore`` into a ``FileStore``; then every byte under the
store's root (objects, metadata, staging) is read back and searched.
"""

import uuid
from pathlib import Path

import pytest
from cryptokit import C64, collect, lk, payload, stream_of

from openphotos.crypto import EncryptedStore, Expect, Role
from openphotos.crypto.ophe import HEADER_LEN
from openphotos.storage import FileStore

WINDOW = 32
STRIDE = 16  # any common substring of WINDOW + STRIDE - 1 = 47 bytes contains an aligned window

CANARIES = [b"CANARY-0001-%04d" % i for i in range(8)]


def fixtures() -> list[bytes]:
    jpeg_like = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00" + b"Exif\x00\x00" + payload(150_000, 1)
    text = b"".join(
        CANARIES[i % len(CANARIES)] + b" The quick brown fox jumps over the lazy dog. " * 3
        for i in range(2000)
    )
    return [
        jpeg_like,
        text,
        b"\x00" * (2 * C64 + 5),  # long runs of one byte
        b"A" * 100,
        b"PGDMP" + payload(C64, 2),  # a pg_dump signature
        b"short secret",
    ]


def aligned_windows(data: bytes) -> set[bytes]:
    return {data[i : i + WINDOW] for i in range(0, max(1, len(data) - WINDOW + 1), STRIDE)}


@pytest.mark.anyio
async def test_bucket_contains_no_plaintext(tmp_path: Path) -> None:
    root = tmp_path / "bucket"
    store = FileStore(root)
    enc = EncryptedStore(store)
    plaintexts = fixtures()
    written = []
    for i, plaintext in enumerate(plaintexts):
        object_id = uuid.uuid4()
        key = f"o/{object_id.hex[-2:]}/{object_id}"
        body = stream_of(plaintext, 10_000) if i % 2 else plaintext
        written.append(await enc.put(key, body, kek=lk(), role=Role.ORIGINAL, object_id=object_id))

    # Everything is still readable.
    for plaintext, obj in zip(plaintexts, written, strict=True):
        exp = Expect.for_kek(lk(), role=Role.ORIGINAL, object_id=obj.object_id)
        stream = await enc.get(
            obj.key, kek=lk(), expect=exp, header=obj.header, plaintext_bytes=obj.plaintext_bytes
        )
        assert await collect(stream) == plaintext

    files = [p for p in root.rglob("*") if p.is_file()]
    stored = [p.read_bytes() for p in files]
    assert sum(len(s) for s in stored) > sum(len(p) for p in plaintexts)

    # Every object starts with the OPHE header and no plaintext format magic.
    for obj in written:
        raw = await collect(await store.get(obj.key))
        assert raw[:4] == b"OPHE"
        assert raw[:HEADER_LEN] == obj.header

    windows: set[bytes] = set()
    for plaintext in plaintexts:
        if len(plaintext) >= WINDOW:
            windows |= aligned_windows(plaintext)
    needles = [*CANARIES, b"short secret", b"quick brown fox", b"JFIF", b"PGDMP", b"Exif\x00\x00"]
    for path, data in zip(files, stored, strict=True):
        for needle in needles:
            assert needle not in data, f"{needle!r} found in {path}"
        for j in range(len(data) - WINDOW + 1):
            assert data[j : j + WINDOW] not in windows, f"plaintext found in {path} at {j}"
