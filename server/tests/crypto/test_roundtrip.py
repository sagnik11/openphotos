"""Round trips over sizes that matter for chunking, and properties of the encryptor."""

import random
import uuid
from pathlib import Path

import pytest
from cryptokit import C64, build, collect, encryptor, expect, lk, obj_id, payload, stream_of

from openphotos.crypto import (
    EncryptedStore,
    Expect,
    FormatError,
    ObjectEncryptor,
    Role,
    decrypt_object,
    decrypt_stream,
)
from openphotos.crypto.ophe import (
    HEADER_LEN,
    OpenedObject,
    ciphertext_length,
    plaintext_length,
)
from openphotos.storage import FileStore, MemoryStore, PreconditionFailed, SizeMismatch

SIZES = [0, 1, 15, 16, 17, C64 - 1, C64, C64 + 1, 2 * C64, 3 * C64 + 7, 5 * 1024 * 1024 + 3]


@pytest.mark.parametrize("size", SIZES)
def test_bytes_round_trip(size: int) -> None:
    plaintext = payload(size, size)
    enc = ObjectEncryptor(lk(), role=Role.ORIGINAL, object_id=obj_id(10))
    ct = enc.encrypt_bytes(plaintext)
    assert len(ct) == ciphertext_length(size, C64)
    assert plaintext_length(len(ct), C64) == size
    assert decrypt_object(ct, lk(), expect(10, Role.ORIGINAL)) == plaintext


@pytest.mark.anyio
@pytest.mark.parametrize("size", SIZES)
async def test_streaming_matches_one_shot(size: int) -> None:
    """Whatever the input piece sizes, the stream is byte-identical to the one-shot encoding."""
    plaintext = payload(size, size)
    _, want = build(10, Role.ORIGINAL, plaintext)
    rng = random.Random(size)  # noqa: S311 - test data
    for piece in (1, 4096, C64, C64 + 1, rng.randrange(1, 200_000)):
        if size > C64 + 1 and piece < 4096:
            continue
        got = await collect(encryptor(10, Role.ORIGINAL).stream(stream_of(plaintext, piece)))
        assert got == want
    opened = OpenedObject(want[:HEADER_LEN], lk(), expect(10, Role.ORIGINAL))
    for length in (size, None):
        out = await collect(opened.decrypt_stream(stream_of(want, 50_001), plaintext_len=length))
        assert out == plaintext
    tiny = 3 if size < 300_000 else 4099  # tiny pieces exercise the reader's buffering
    out = await collect(decrypt_stream(stream_of(want, tiny), lk(), expect(10, Role.ORIGINAL)))
    assert out == plaintext


@pytest.mark.anyio
async def test_streaming_bytes_source_and_size_check() -> None:
    plaintext = payload(3 * C64, 1)
    enc = encryptor(10, Role.ORIGINAL)
    ct = await collect(enc.stream(plaintext, size=len(plaintext)))
    assert decrypt_object(ct, lk(), expect(10, Role.ORIGINAL)) == plaintext
    with pytest.raises(SizeMismatch):
        await collect(encryptor(10, Role.ORIGINAL).stream(plaintext, size=len(plaintext) - 1))
    with pytest.raises(SizeMismatch):
        await collect(encryptor(10, Role.ORIGINAL).stream(plaintext, size=len(plaintext) + 1))


def test_encryptor_is_single_use() -> None:
    enc = ObjectEncryptor(lk(), role=Role.ORIGINAL, object_id=obj_id(10))
    enc.encrypt_bytes(b"one")
    with pytest.raises(RuntimeError):
        enc.encrypt_bytes(b"two")
    with pytest.raises(RuntimeError):
        enc.stream(b"two")


def test_same_plaintext_gives_different_ciphertexts() -> None:
    plaintext = payload(100_000, 7)
    a = ObjectEncryptor(lk(), role=Role.ORIGINAL, object_id=obj_id(10)).encrypt_bytes(plaintext)
    b = ObjectEncryptor(lk(), role=Role.ORIGINAL, object_id=obj_id(10)).encrypt_bytes(plaintext)
    assert a[:48] == b[:48]  # same fixed header
    assert a[48:108] != b[48:108]  # fresh wrap nonce and data key
    assert a[108:] != b[108:]
    for ct in (a, b):
        assert decrypt_object(ct, lk(), expect(10, Role.ORIGINAL)) == plaintext


def test_writers_use_64_kib_chunks() -> None:
    enc = ObjectEncryptor(lk(), role=Role.THUMB256, object_id=obj_id(10))
    assert enc.header_bytes[6] == 16
    assert enc.header.chunk_size == C64


def test_plaintext_length_rejects_impossible_lengths() -> None:
    for bad in (0, HEADER_LEN, HEADER_LEN + 15):
        with pytest.raises(FormatError):
            plaintext_length(bad, C64)
    for extra in range(1, 17):  # a full chunk followed by 1..16 bytes is never canonical
        with pytest.raises(FormatError):
            plaintext_length(HEADER_LEN + C64 + 16 + extra, C64)


def _key(object_id: uuid.UUID) -> str:
    return f"o/{object_id.hex[-2:]}/{object_id}"


@pytest.mark.anyio
@pytest.mark.parametrize("backend", ["memory", "file"])
async def test_encrypted_store_round_trip(backend: str, tmp_path: Path) -> None:
    store = MemoryStore() if backend == "memory" else FileStore(tmp_path / "store")
    enc = EncryptedStore(store)
    for size in (0, 1, C64 - 1, C64, C64 + 1, 2 * 1024 * 1024 + 5):
        plaintext = payload(size, size)
        object_id = uuid.uuid4()
        key = _key(object_id)
        written = await enc.put(
            key,
            stream_of(plaintext, 10_000),
            kek=lk(),
            role=Role.ORIGINAL,
            object_id=object_id,
            size=size,
        )
        assert written.plaintext_bytes == size
        assert written.ciphertext_bytes == ciphertext_length(size, C64) == written.info.size
        assert len(written.header) == HEADER_LEN
        exp = Expect.for_kek(lk(), role=Role.ORIGINAL, object_id=object_id)
        got = await collect(
            await enc.get(key, kek=lk(), expect=exp, header=written.header, plaintext_bytes=size)
        )
        assert got == plaintext
        # Recovery mode: header and length from the bucket only.
        got = await collect(
            await enc.get(key, kek=lk(), expect=exp, header=None, plaintext_bytes=None)
        )
        assert got == plaintext
        info = await store.head(key)
        assert info is not None
        assert info.content_type == "application/octet-stream"


@pytest.mark.anyio
async def test_encrypted_store_rules() -> None:
    store = MemoryStore()
    enc = EncryptedStore(store)
    object_id = uuid.uuid4()
    key = _key(object_id)
    with pytest.raises(FormatError):  # the key must name the object
        await enc.put(_key(uuid.uuid4()), b"x", kek=lk(), role=Role.ORIGINAL, object_id=object_id)
    written = await enc.put(key, b"x", kek=lk(), role=Role.ORIGINAL, object_id=object_id)
    with pytest.raises(PreconditionFailed):  # write-once
        await enc.put(key, b"y", kek=lk(), role=Role.ORIGINAL, object_id=object_id)
    other = uuid.uuid4()
    with pytest.raises(SizeMismatch):
        await enc.put(_key(other), b"abc", kek=lk(), role=Role.ORIGINAL, object_id=other, size=4)
    assert not await store.exists(_key(other))
    exp = Expect.for_kek(lk(), role=Role.ORIGINAL, object_id=object_id)
    with pytest.raises(FormatError):  # reading another object's key
        await enc.get(
            _key(uuid.uuid4()), kek=lk(), expect=exp, header=written.header, plaintext_bytes=1
        )
    # A damaged stored header is an integrity error even though the chunks are intact.
    stored = await collect(await store.get(key))
    await store.put(key, stored[:50] + bytes([stored[50] ^ 1]) + stored[51:])
    with pytest.raises(FormatError):
        await collect(
            await enc.get(key, kek=lk(), expect=exp, header=written.header, plaintext_bytes=1)
        )
