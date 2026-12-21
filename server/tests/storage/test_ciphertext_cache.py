"""The ciphertext cache: hits and misses, the byte bound, atomic writes, one bucket read for many
concurrent requests, what it refuses to hold, and that what it holds is ciphertext."""

import asyncio
import os
import uuid
from collections.abc import AsyncIterator
from pathlib import Path

import pytest

from openphotos.config import Settings
from openphotos.crypto.keks import Kek, KekKind
from openphotos.crypto.ophe import Expect, Role
from openphotos.crypto.store import EncryptedStore
from openphotos.storage import MemoryStore
from openphotos.storage.ciphertext_cache import CiphertextCache, open_ciphertext_cache
from openphotos.storage.errors import SizeMismatch, StorageUnavailable
from openphotos.storage.types import ByteRange

pytestmark = pytest.mark.anyio

LIBRARY = uuid.UUID("01940000-0000-7000-8000-0000000000b2")
KEK = Kek(KekKind.LIBRARY, LIBRARY, 1, bytes(range(1, 33)))
JPEG = b"\xff\xd8\xff\xe0" + b"JFIF-looking plaintext " * 600
WEBP = b"RIFF\x10\x00\x00\x00WEBPVP8 " + bytes(range(256)) * 40


def key_of(n: int, prefix: str = "d") -> str:
    return f"{prefix}/{n:02x}/{uuid.UUID(int=n + 1)}"


class Bucket:
    """Raw ciphertext objects with a counter for every read, as a bucket has."""

    def __init__(self, delay: float = 0.0) -> None:
        self.objects: dict[str, bytes] = {}
        self.gets = 0
        self.delay = delay
        self.fail_next = 0

    def put(self, key: str, data: bytes) -> bytes:
        self.objects[key] = data
        return data

    def fetch_for(self, key: str):  # noqa: ANN201
        async def fetch() -> AsyncIterator[bytes]:
            self.gets += 1
            if self.delay:
                await asyncio.sleep(self.delay)
            if self.fail_next:
                self.fail_next -= 1
                raise StorageUnavailable("bucket down")
            data = self.objects[key]

            async def chunks() -> AsyncIterator[bytes]:
                for i in range(0, len(data), 700):
                    yield data[i : i + 700]

            return chunks()

        return fetch


def blob(n: int, size: int = 400) -> bytes:
    return bytes((n * 37 + i) % 251 for i in range(size))


def files(directory: Path) -> list[Path]:
    return sorted(p for p in directory.rglob("*") if p.is_file())


@pytest.fixture
def cache(tmp_path: Path) -> CiphertextCache:
    return CiphertextCache(tmp_path / "cache", max_bytes=10_000, max_object_bytes=2_000)


# --- Hits and misses --------------------------------------------------------------------------


async def test_miss_reads_the_bucket_once_and_then_hits(cache: CiphertextCache) -> None:
    bucket = Bucket()
    data = bucket.put(key_of(1), blob(1))
    first = await cache.read(key_of(1), len(data), bucket.fetch_for(key_of(1)))
    second = await cache.read(key_of(1), len(data), bucket.fetch_for(key_of(1)))
    assert first == second == data
    assert bucket.gets == 1
    assert (cache.stats.hits, cache.stats.misses, cache.stats.fetches) == (1, 1, 1)
    assert (cache.stats.entries, cache.stats.bytes) == (1, len(data))
    assert key_of(1) in cache and key_of(2) not in cache


async def test_a_new_process_finds_what_the_old_one_left(tmp_path: Path) -> None:
    bucket = Bucket()
    data = bucket.put(key_of(1), blob(1))
    first = CiphertextCache(tmp_path, 10_000)
    await first.read(key_of(1), len(data), bucket.fetch_for(key_of(1)))
    again = CiphertextCache(tmp_path, 10_000)
    assert again.stats.entries == 1
    assert await again.read(key_of(1), len(data), bucket.fetch_for(key_of(1))) == data
    assert bucket.gets == 1


async def test_a_file_of_the_wrong_length_is_a_miss_and_is_healed(
    cache: CiphertextCache,
) -> None:
    bucket = Bucket()
    data = bucket.put(key_of(1), blob(1))
    await cache.read(key_of(1), len(data), bucket.fetch_for(key_of(1)))
    (path,) = files(cache.directory)
    path.write_bytes(data[:100])  # truncated behind the cache's back
    assert await cache.read(key_of(1), len(data), bucket.fetch_for(key_of(1))) == data
    assert path.read_bytes() == data and bucket.gets == 2
    path.unlink()  # gone entirely
    assert await cache.read(key_of(1), len(data), bucket.fetch_for(key_of(1))) == data
    assert bucket.gets == 3


async def test_the_bucket_returning_other_bytes_than_expected_caches_nothing(
    cache: CiphertextCache,
) -> None:
    bucket = Bucket()
    bucket.put(key_of(1), blob(1, 300))
    with pytest.raises(SizeMismatch):
        await cache.read(key_of(1), 400, bucket.fetch_for(key_of(1)))
    assert files(cache.directory) == [] and cache.stats.entries == 0
    bucket.put(key_of(2), blob(2, 500))
    with pytest.raises(SizeMismatch):
        await cache.read(key_of(2), 400, bucket.fetch_for(key_of(2)))
    assert files(cache.directory) == []


# --- What is never held -----------------------------------------------------------------------


async def test_originals_and_big_objects_are_never_cached(cache: CiphertextCache) -> None:
    bucket = Bucket()
    original = bucket.put(key_of(1, "o"), blob(1))
    big = bucket.put(key_of(2), blob(2, 2_001))  # one byte over max_object_bytes
    assert not cache.accepts(key_of(1, "o"), len(original))
    assert not cache.accepts(key_of(2), len(big))
    assert not cache.accepts(key_of(3), 0)
    assert cache.accepts(key_of(3), 2_000)
    for key, data in ((key_of(1, "o"), original), (key_of(2), big)):
        with pytest.raises(ValueError, match="not cacheable"):
            await cache.read(key, len(data), bucket.fetch_for(key))
    assert bucket.gets == 0 and files(cache.directory) == []


def test_the_object_limit_cannot_exceed_the_cache_size(tmp_path: Path) -> None:
    small = CiphertextCache(tmp_path, max_bytes=1_000, max_object_bytes=5_000)
    assert small.max_object_bytes == 1_000
    with pytest.raises(ValueError, match="positive"):
        CiphertextCache(tmp_path, max_bytes=0)


# --- The byte bound ---------------------------------------------------------------------------


async def test_least_recently_used_entries_go_first_and_the_bound_holds(
    cache: CiphertextCache,
) -> None:
    bucket = Bucket()
    for n in range(1, 8):
        bucket.put(key_of(n), blob(n, 1_000))
    for n in range(1, 8):  # seven objects of 1000 bytes fit in 10_000
        await cache.read(key_of(n), 1_000, bucket.fetch_for(key_of(n)))
    assert cache.stats.entries == 7 and cache.stats.evictions == 0
    await cache.read(key_of(1), 1_000, bucket.fetch_for(key_of(1)))  # 1 is now the newest
    for n in range(8, 12):
        bucket.put(key_of(n), blob(n, 1_000))
        await cache.read(key_of(n), 1_000, bucket.fetch_for(key_of(n)))
    on_disk = sum(p.stat().st_size for p in files(cache.directory))
    assert on_disk == cache.stats.bytes <= cache.max_bytes
    assert cache.stats.entries == 10 and cache.stats.evictions == 1
    assert key_of(2) not in cache  # the oldest untouched one went
    assert key_of(1) in cache  # the one that was read again stayed


async def test_the_total_never_exceeds_the_bound_under_a_stream_of_objects(
    cache: CiphertextCache,
) -> None:
    bucket = Bucket()
    for n in range(60):
        size = 200 + (n * 97) % 1_700
        bucket.put(key_of(n), blob(n, size))
        await cache.read(key_of(n), size, bucket.fetch_for(key_of(n)))
        assert cache.stats.bytes <= cache.max_bytes
    assert sum(p.stat().st_size for p in files(cache.directory)) == cache.stats.bytes
    assert key_of(59) in cache  # the newest is always kept


async def test_opening_a_cache_over_budget_trims_it_and_removes_temp_files(tmp_path: Path) -> None:
    big = CiphertextCache(tmp_path, max_bytes=100_000)
    bucket = Bucket()
    for n in range(10):
        bucket.put(key_of(n), blob(n, 1_000))
        await big.read(key_of(n), 1_000, bucket.fetch_for(key_of(n)))
    leftover = next(iter(files(tmp_path))).with_name("deadbeef.0123.tmp")
    leftover.write_bytes(b"half a file")
    smaller = CiphertextCache(tmp_path, max_bytes=4_500)
    assert smaller.stats.bytes <= 4_500 and smaller.stats.entries == 4
    assert not leftover.exists()
    assert all(not p.name.endswith(".tmp") for p in files(tmp_path))


async def test_evict_removes_files_and_entries(cache: CiphertextCache) -> None:
    bucket = Bucket()
    for n in (1, 2):
        bucket.put(key_of(n), blob(n))
        await cache.read(key_of(n), 400, bucket.fetch_for(key_of(n)))
    assert cache.evict([key_of(1), key_of(9)]) == 1  # a key that is not held is fine
    assert key_of(1) not in cache and len(files(cache.directory)) == 1
    await cache.read(key_of(1), 400, bucket.fetch_for(key_of(1)))
    assert bucket.gets == 3  # evicted means read again
    cache.clear()
    assert files(cache.directory) == [] and cache.stats.bytes == 0


# --- Atomic writes ----------------------------------------------------------------------------


async def test_a_failed_rename_leaves_no_file_and_does_not_fail_the_request(
    cache: CiphertextCache, monkeypatch: pytest.MonkeyPatch
) -> None:
    bucket = Bucket()
    data = bucket.put(key_of(1), blob(1))

    def broken(*_: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(os, "replace", broken)
    assert await cache.read(key_of(1), len(data), bucket.fetch_for(key_of(1))) == data
    assert files(cache.directory) == [] and cache.stats.entries == 0  # not even a temp file


async def test_readers_never_see_a_partial_file(cache: CiphertextCache) -> None:
    """While 30 objects are written, a poller looks at every file that is not a temp file: each
    is complete."""
    bucket = Bucket(delay=0.002)
    sizes = {}
    for n in range(30):
        sizes[key_of(n)] = 300 + n * 40
        bucket.put(key_of(n), blob(n, sizes[key_of(n)]))
    wide = CiphertextCache(cache.directory, max_bytes=10**7, max_object_bytes=2_000)
    seen: list[tuple[str, int]] = []
    done = asyncio.Event()

    async def poll() -> None:
        while not done.is_set():
            for path in wide.directory.rglob("*"):
                if path.is_file() and not path.name.endswith(".tmp"):
                    seen.append((path.name, path.stat().st_size))
            await asyncio.sleep(0)

    poller = asyncio.create_task(poll())
    await asyncio.gather(*(wide.read(k, s, bucket.fetch_for(k)) for k, s in sizes.items()))
    done.set()
    await poller
    expected = {p.name: p.stat().st_size for p in files(wide.directory)}
    assert len(expected) == 30 and seen
    assert all(size == expected[name] for name, size in seen)


# --- Concurrency ------------------------------------------------------------------------------


async def test_fifty_simultaneous_requests_do_one_bucket_read(cache: CiphertextCache) -> None:
    bucket = Bucket(delay=0.05)
    data = bucket.put(key_of(1), blob(1))
    results = await asyncio.gather(
        *(cache.read(key_of(1), len(data), bucket.fetch_for(key_of(1))) for _ in range(50))
    )
    assert bucket.gets == 1 and all(r == data for r in results)
    assert cache.stats.fetches == 1 and cache.stats.waits == 49
    assert len(files(cache.directory)) == 1


async def test_different_keys_are_read_in_parallel(cache: CiphertextCache) -> None:
    bucket = Bucket(delay=0.1)
    for n in range(10):
        bucket.put(key_of(n), blob(n))
    loop = asyncio.get_running_loop()
    start = loop.time()
    await asyncio.gather(
        *(cache.read(key_of(n), 400, bucket.fetch_for(key_of(n))) for n in range(10))
    )
    assert loop.time() - start < 0.5  # ten reads of 0.1 s overlap
    assert bucket.gets == 10


async def test_an_error_reaches_everyone_waiting_and_is_not_remembered(
    cache: CiphertextCache,
) -> None:
    bucket = Bucket(delay=0.02)
    data = bucket.put(key_of(1), blob(1))
    bucket.fail_next = 1
    outcomes = await asyncio.gather(
        *(cache.read(key_of(1), len(data), bucket.fetch_for(key_of(1))) for _ in range(5)),
        return_exceptions=True,
    )
    assert all(isinstance(o, StorageUnavailable) for o in outcomes) and bucket.gets == 1
    assert await cache.read(key_of(1), len(data), bucket.fetch_for(key_of(1))) == data


async def test_a_request_that_gives_up_does_not_cancel_the_read_others_wait_for(
    cache: CiphertextCache,
) -> None:
    bucket = Bucket(delay=0.1)
    data = bucket.put(key_of(1), blob(1))
    impatient = asyncio.create_task(cache.read(key_of(1), len(data), bucket.fetch_for(key_of(1))))
    patient = asyncio.create_task(cache.read(key_of(1), len(data), bucket.fetch_for(key_of(1))))
    await asyncio.sleep(0.02)
    impatient.cancel()
    assert await patient == data
    assert bucket.gets == 1 and key_of(1) in cache


# --- It is ciphertext -------------------------------------------------------------------------


async def test_cached_files_are_the_bucket_objects_and_contain_no_image_bytes(
    tmp_path: Path,
) -> None:
    store = MemoryStore()
    estore = EncryptedStore(store)
    cache = CiphertextCache(tmp_path / "c", max_bytes=10**7)
    for plain in (JPEG, WEBP):
        object_id = uuid.uuid4()
        key = f"d/{object_id.hex[-2:]}/{object_id}"
        written = await estore.put(key, plain, kek=KEK, role=Role.THUMB_S, object_id=object_id)
        expect = Expect.for_kek(KEK, role=Role.THUMB_S, object_id=object_id)
        stream = await estore.get(
            key,
            kek=KEK,
            expect=expect,
            header=written.header,
            plaintext_bytes=written.plaintext_bytes,
            cache=cache,
        )
        assert b"".join([c async for c in stream]) == plain
        stored = b"".join([c async for c in await store.get(key)])
        (held,) = [p for p in files(cache.directory) if p.stat().st_size == len(stored)]
        raw = held.read_bytes()
        assert raw == stored  # exactly what the bucket has: still OPHE-encrypted
        assert raw[:4] == b"OPHE"
        assert not raw.startswith((b"\xff\xd8\xff", b"RIFF", b"\x89PNG"))
        assert b"WEBP" not in raw and b"JFIF" not in raw and b"VP8 " not in raw
        held.unlink()
        cache.clear()
    # Nothing in the directory tree names a bucket key or an object id either.
    assert all(len(p.name) == 64 for p in files(cache.directory)) or files(cache.directory) == []


async def test_get_through_the_cache_equals_get_from_the_bucket_for_whole_and_ranges(
    tmp_path: Path,
) -> None:
    store = MemoryStore()
    estore = EncryptedStore(store)
    cache = CiphertextCache(tmp_path, max_bytes=10**7)
    plain = bytes((i * 7) % 256 for i in range(150_000))  # three 64 KiB chunks, the last partial
    object_id = uuid.uuid4()
    key = f"d/{object_id.hex[-2:]}/{object_id}"
    written = await estore.put(key, plain, kek=KEK, role=Role.PREVIEW2048, object_id=object_id)
    expect = Expect.for_kek(KEK, role=Role.PREVIEW2048, object_id=object_id)
    common = {
        "kek": KEK,
        "expect": expect,
        "header": written.header,
        "plaintext_bytes": written.plaintext_bytes,
    }
    whole = b"".join([c async for c in await estore.get(key, cache=cache, **common)])
    assert whole == plain
    for start, end in (
        (0, 0),
        (0, 99),
        (65_530, 65_540),
        (70_000, None),
        (149_999, None),
        (1, 149_998),
    ):
        rng = ByteRange(start, end)
        via_cache = b"".join(
            [c async for c in await estore.get_range(key, rng, cache=cache, **common)]
        )
        direct = b"".join([c async for c in await estore.get_range(key, rng, **common)])
        assert via_cache == direct == plain[start : (end + 1) if end is not None else None]
    assert cache.stats.fetches == 1  # the whole object was read once for all of them


async def test_an_original_is_read_from_the_bucket_even_when_a_cache_is_passed(
    tmp_path: Path,
) -> None:
    store = MemoryStore()
    estore = EncryptedStore(store)
    cache = CiphertextCache(tmp_path, max_bytes=10**7)
    object_id = uuid.uuid4()
    key = f"o/{object_id.hex[-2:]}/{object_id}"
    written = await estore.put(key, WEBP, kek=KEK, role=Role.ORIGINAL, object_id=object_id)
    stream = await estore.get(
        key,
        kek=KEK,
        expect=Expect.for_kek(KEK, role=Role.ORIGINAL, object_id=object_id),
        header=written.header,
        plaintext_bytes=written.plaintext_bytes,
        cache=cache,
    )
    assert b"".join([c async for c in stream]) == WEBP
    assert files(cache.directory) == [] and cache.stats == type(cache.stats)()


# --- Settings ---------------------------------------------------------------------------------


def test_the_cache_is_off_until_a_directory_is_configured(tmp_path: Path) -> None:
    assert open_ciphertext_cache(Settings(log_format="console")) is None
    on = open_ciphertext_cache(
        Settings(
            log_format="console",
            ciphertext_cache_dir=tmp_path / "x",
            ciphertext_cache_bytes=5 * 1024 * 1024,
            ciphertext_cache_max_object_bytes=4096,
        )
    )
    assert on is not None and on.max_bytes == 5 * 1024 * 1024 and on.max_object_bytes == 4096
    assert (tmp_path / "x").is_dir()


def test_the_defaults_are_two_gib_and_half_a_mib() -> None:
    settings = Settings(log_format="console")
    assert settings.ciphertext_cache_bytes == 2 * 1024**3
    assert settings.ciphertext_cache_max_object_bytes == 512 * 1024


def test_an_unusable_directory_turns_the_cache_off_instead_of_failing(tmp_path: Path) -> None:
    not_a_directory = tmp_path / "file"
    not_a_directory.write_bytes(b"x")
    assert (
        open_ciphertext_cache(
            Settings(log_format="console", ciphertext_cache_dir=not_a_directory / "sub")
        )
        is None
    )
