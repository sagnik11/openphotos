"""Range reads through ``EncryptedStore`` (design 3.5), checked against plaintext slices."""

import random
import uuid
from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from cryptokit import C64, collect, lk, payload

from openphotos.crypto import EncryptedStore, Expect, FormatError, Role, plan_range
from openphotos.crypto.ophe import HEADER_LEN
from openphotos.storage import ByteRange, FileStore, InvalidRange, MemoryStore, ObjectStore

TAG = 16
L = 3 * C64 + 1234  # four chunks, the last one partial


class RecordingStore(MemoryStore):
    """A MemoryStore that records the byte ranges requested from it."""

    def __init__(self) -> None:
        super().__init__()
        self.ranges: list[ByteRange | None] = []

    async def get(self, key: str, *, byte_range: ByteRange | None = None) -> AsyncIterator[bytes]:
        self.ranges.append(byte_range)
        return await super().get(key, byte_range=byte_range)


@pytest.fixture(params=["memory", "file"])
def store(request: pytest.FixtureRequest, tmp_path: Path) -> ObjectStore:
    return MemoryStore() if request.param == "memory" else FileStore(tmp_path / "store")


async def put(store: ObjectStore, plaintext: bytes) -> tuple[EncryptedStore, dict[str, object]]:
    object_id = uuid.uuid4()
    key = f"o/{object_id.hex[-2:]}/{object_id}"
    enc = EncryptedStore(store)
    written = await enc.put(key, plaintext, kek=lk(), role=Role.ORIGINAL, object_id=object_id)
    assert written.plaintext_bytes == len(plaintext)
    kw: dict[str, object] = {
        "key": key,
        "kek": lk(),
        "expect": Expect.for_kek(lk(), role=Role.ORIGINAL, object_id=object_id),
        "header": written.header,
        "plaintext_bytes": written.plaintext_bytes,
    }
    return enc, kw


async def read_range(enc: EncryptedStore, kw: dict[str, object], byte_range: ByteRange) -> bytes:
    return await collect(await enc.get_range(byte_range=byte_range, **kw))  # pyright: ignore[reportArgumentType]


CASES = [
    ("first byte", 0, 0),
    ("start of object", 0, 99),
    ("last byte of chunk 0", C64 - 1, C64 - 1),
    ("first byte of chunk 1", C64, C64),
    ("across one boundary", C64 - 10, C64 + 10),
    ("across two boundaries", C64 - 1, 2 * C64),
    ("whole chunk 1", C64, 2 * C64 - 1),
    ("middle", 100_000, 150_000),
    ("single byte in the middle", 131_073, 131_073),
    ("last chunk only", 3 * C64, L - 1),
    ("last byte", L - 1, L - 1),
    ("whole object", 0, L - 1),
]


@pytest.mark.anyio
@pytest.mark.parametrize(("name", "a", "b"), CASES, ids=[c[0] for c in CASES])
async def test_ranges(store: ObjectStore, name: str, a: int, b: int) -> None:
    plaintext = payload(L, 1)
    enc, kw = await put(store, plaintext)
    assert await read_range(enc, kw, ByteRange(a, b)) == plaintext[a : b + 1]


@pytest.mark.anyio
async def test_open_ended_and_clamped(store: ObjectStore) -> None:
    plaintext = payload(L, 2)
    enc, kw = await put(store, plaintext)
    assert await read_range(enc, kw, ByteRange(0)) == plaintext
    assert await read_range(enc, kw, ByteRange(70_000)) == plaintext[70_000:]
    assert await read_range(enc, kw, ByteRange(L - 1)) == plaintext[-1:]
    assert await read_range(enc, kw, ByteRange(L - 5, L + 1000)) == plaintext[-5:]
    assert await read_range(enc, kw, ByteRange(10, 10**15)) == plaintext[10:]


@pytest.mark.anyio
async def test_out_of_bounds(store: ObjectStore) -> None:
    plaintext = payload(1000, 3)
    enc, kw = await put(store, plaintext)
    for start in (1000, 1001, 10**12):
        with pytest.raises(InvalidRange):
            await enc.get_range(byte_range=ByteRange(start), **kw)  # pyright: ignore[reportArgumentType]
    with pytest.raises(InvalidRange):
        ByteRange(5, 3)
    with pytest.raises(InvalidRange):
        ByteRange(-1)


@pytest.mark.anyio
async def test_empty_object_has_no_satisfiable_range(store: ObjectStore) -> None:
    enc, kw = await put(store, b"")
    with pytest.raises(InvalidRange):
        await enc.get_range(byte_range=ByteRange(0), **kw)  # pyright: ignore[reportArgumentType]
    assert await collect(await enc.get(**kw)) == b""  # pyright: ignore[reportArgumentType]


@pytest.mark.anyio
async def test_fetches_only_the_covering_chunks() -> None:
    store = RecordingStore()
    plaintext = payload(L, 4)
    enc, kw = await put(store, plaintext)
    full = C64 + TAG
    expectations = [
        # (plaintext range, ciphertext range fetched)
        ((100_000, 100_010), (HEADER_LEN + full, HEADER_LEN + 2 * full - 1)),
        ((C64 + 5, 2 * C64 + 5), (HEADER_LEN + full, HEADER_LEN + 3 * full - 1)),
        ((3 * C64, L - 1), (HEADER_LEN + 3 * full, HEADER_LEN + 3 * full + 1234 + TAG - 1)),
        # A range that starts in chunk 0 also fetches the stored header to compare it.
        ((5, 10), (0, HEADER_LEN + full - 1)),
    ]
    for (a, b), (ct_a, ct_b) in expectations:
        store.ranges.clear()
        assert await read_range(enc, kw, ByteRange(a, b)) == plaintext[a : b + 1]
        assert store.ranges == [ByteRange(ct_a, ct_b)]


def test_plan_range_validation() -> None:
    with pytest.raises(InvalidRange):
        plan_range(0, 0, 0, 16)
    with pytest.raises(InvalidRange):
        plan_range(5, 4, 100, 16)
    with pytest.raises(InvalidRange):
        plan_range(0, 100, 100, 16)
    with pytest.raises(FormatError):
        plan_range(0, 0, 100, 11)
    with pytest.raises(FormatError):
        plan_range(0, 0, (1 << 40) + 1, 16)


@pytest.mark.anyio
async def test_truncated_bucket_object() -> None:
    """A truncated object fails a range that needs the missing bytes; earlier chunks still read."""
    store = MemoryStore()
    plaintext = payload(L, 5)
    enc, kw = await put(store, plaintext)
    key = str(kw["key"])
    stored = await collect(await store.get(key))
    await store.put(key, stored[:-500])
    with pytest.raises(FormatError):
        await read_range(enc, kw, ByteRange(L - 10))
    assert await read_range(enc, kw, ByteRange(70_000, 70_100)) == plaintext[70_000:70_101]
    await store.put(key, stored[: HEADER_LEN + 3 * (C64 + TAG)])  # drop the final chunk
    with pytest.raises(FormatError):
        await read_range(enc, kw, ByteRange(3 * C64))


@pytest.mark.anyio
async def test_random_ranges_against_plaintext(store: ObjectStore) -> None:
    rng = random.Random(6)  # noqa: S311 - test data
    for size in (1, C64 - 1, C64, C64 + 1, 2 * C64, 5 * C64 + 17):
        plaintext = payload(size, size)
        enc, kw = await put(store, plaintext)
        for _ in range(12):
            a = rng.randrange(size)
            b = rng.randrange(a, min(size, a + 3 * C64))
            end = None if rng.random() < 0.2 else b
            want = plaintext[a:] if end is None else plaintext[a : b + 1]
            assert await read_range(enc, kw, ByteRange(a, end)) == want
