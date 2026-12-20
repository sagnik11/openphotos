"""Reusable conformance suite for ``ObjectStore`` adapters.

To run it against an adapter, subclass ``ObjectStoreConformance`` in a ``test_*.py`` file and
provide a ``store`` fixture. Nothing else is needed::

    class TestS3Store(ObjectStoreConformance):
        @pytest.fixture
        def store(self, minio_bucket):
            return S3Store(...)

Every test writes under a unique ``prefix`` so the suite can share a bucket with other runs and
leaves nothing behind that matters; tests that list use that prefix only.
"""

import hashlib
import random
import uuid
from collections.abc import AsyncIterator

import anyio
import pytest
from anyio.lowlevel import checkpoint

from openphotos.storage import (
    ByteRange,
    InvalidKey,
    InvalidPart,
    InvalidRange,
    NotFound,
    NotSupported,
    ObjectStore,
    PartRef,
    PreconditionFailed,
    SizeMismatch,
)
from openphotos.storage.types import MIN_PART_SIZE

PART = MIN_PART_SIZE  # the smallest non-final part every S3-compatible provider accepts


def payload(size: int, seed: int = 0) -> bytes:
    return random.Random(seed).randbytes(size)  # noqa: S311 - test data


async def stream_of(data: bytes, chunk: int = 64 * 1024) -> AsyncIterator[bytes]:
    for i in range(0, len(data), chunk):
        yield data[i : i + chunk]
        await checkpoint()


async def read(store: ObjectStore, key: str, byte_range: ByteRange | None = None) -> bytes:
    stream = await store.get(key, byte_range=byte_range)
    return b"".join([chunk async for chunk in stream])


BAD_KEYS = [
    "",
    "/leading",
    "trailing/",
    "a//b",
    "../escape",
    "a/../b",
    "a/./b",
    "..",
    ".",
    "back\\slash",
    "has space",
    "ctrl\x00char",
    "café",
    "trailing-dot./x",
    "/".join(["a" * 100] * 11),  # 1099 bytes
    ("s" * 201) + "/x",
]


@pytest.mark.anyio
class ObjectStoreConformance:
    """Subclass and define a ``store`` fixture returning an empty-enough ``ObjectStore``."""

    @pytest.fixture
    def prefix(self) -> str:
        return f"conformance/{uuid.uuid4().hex}/"

    # -- put and get -------------------------------------------------------------------------

    async def test_implements_protocol(self, store: ObjectStore) -> None:
        assert isinstance(store, ObjectStore)

    async def test_put_get_round_trip(self, store: ObjectStore, prefix: str) -> None:
        key = prefix + "photo.bin"
        data = bytes(range(256)) * 10
        info = await store.put(key, data, content_type="image/jpeg")
        assert (info.key, info.size, info.content_type) == (key, len(data), "image/jpeg")
        assert info.etag
        assert info.last_modified.tzinfo is not None
        assert await read(store, key) == data
        assert await store.head(key) == info

    async def test_put_without_content_type(self, store: ObjectStore, prefix: str) -> None:
        info = await store.put(prefix + "k", b"x")
        head = await store.head(prefix + "k")
        assert head is not None
        assert head.size == info.size == 1

    async def test_put_empty_object(self, store: ObjectStore, prefix: str) -> None:
        info = await store.put(prefix + "empty", b"")
        assert info.size == 0
        assert await read(store, prefix + "empty") == b""
        assert await store.exists(prefix + "empty")

    async def test_put_large_stream(self, store: ObjectStore, prefix: str) -> None:
        data = payload(12 * 1024 * 1024 + 123, seed=7)
        info = await store.put(prefix + "big", stream_of(data), size=len(data))
        assert info.size == len(data)
        digest = hashlib.sha256()
        async for chunk in await store.get(prefix + "big"):
            digest.update(chunk)
        assert digest.hexdigest() == hashlib.sha256(data).hexdigest()

    async def test_put_stream_without_declared_size(self, store: ObjectStore, prefix: str) -> None:
        data = payload(300_000, seed=3)
        await store.put(prefix + "s", stream_of(data, chunk=7919))
        assert await read(store, prefix + "s") == data

    async def test_put_size_mismatch_stores_nothing(self, store: ObjectStore, prefix: str) -> None:
        with pytest.raises(SizeMismatch):
            await store.put(prefix + "short", stream_of(b"abc"), size=10)
        with pytest.raises(SizeMismatch):
            await store.put(prefix + "long", b"abcdef", size=2)
        assert await store.head(prefix + "short") is None
        assert await store.head(prefix + "long") is None

    async def test_failed_stream_keeps_previous_object(
        self, store: ObjectStore, prefix: str
    ) -> None:
        key = prefix + "keep"
        await store.put(key, b"original")

        async def broken() -> AsyncIterator[bytes]:
            yield b"partial"
            raise RuntimeError("client went away")

        with pytest.raises(RuntimeError):
            await store.put(key, broken())
        assert await read(store, key) == b"original"

    async def test_get_missing_raises_not_found(self, store: ObjectStore, prefix: str) -> None:
        with pytest.raises(NotFound):
            await store.get(prefix + "missing")

    async def test_binary_safe(self, store: ObjectStore, prefix: str) -> None:
        data = b"\x00\xff\r\n\x1a" * 1000
        await store.put(prefix + "bin", data)
        assert await read(store, prefix + "bin") == data

    # -- range reads -------------------------------------------------------------------------

    @pytest.fixture
    async def ranged(self, store: ObjectStore, prefix: str) -> tuple[str, bytes]:
        data = payload(10_000, seed=1)
        await store.put(prefix + "r", data)
        return prefix + "r", data

    async def test_range_start(self, store: ObjectStore, ranged: tuple[str, bytes]) -> None:
        key, data = ranged
        assert await read(store, key, ByteRange(0, 99)) == data[:100]

    async def test_range_middle(self, store: ObjectStore, ranged: tuple[str, bytes]) -> None:
        key, data = ranged
        assert await read(store, key, ByteRange(4000, 4999)) == data[4000:5000]

    async def test_range_end(self, store: ObjectStore, ranged: tuple[str, bytes]) -> None:
        key, data = ranged
        assert await read(store, key, ByteRange(9900, 9999)) == data[9900:]

    async def test_range_open_ended(self, store: ObjectStore, ranged: tuple[str, bytes]) -> None:
        key, data = ranged
        assert await read(store, key, ByteRange(9000)) == data[9000:]
        assert await read(store, key, ByteRange(0)) == data

    async def test_range_single_byte(self, store: ObjectStore, ranged: tuple[str, bytes]) -> None:
        key, data = ranged
        assert await read(store, key, ByteRange(5, 5)) == data[5:6]
        assert await read(store, key, ByteRange(9999, 9999)) == data[9999:]

    async def test_range_end_past_object_is_clamped(
        self, store: ObjectStore, ranged: tuple[str, bytes]
    ) -> None:
        key, data = ranged
        assert await read(store, key, ByteRange(9990, 50_000)) == data[9990:]

    async def test_range_start_out_of_bounds(
        self, store: ObjectStore, ranged: tuple[str, bytes]
    ) -> None:
        key, _ = ranged
        for start in (10_000, 10_001, 1_000_000):
            with pytest.raises(InvalidRange):
                await store.get(key, byte_range=ByteRange(start))

    async def test_range_on_empty_object(self, store: ObjectStore, prefix: str) -> None:
        await store.put(prefix + "e", b"")
        with pytest.raises(InvalidRange):
            await store.get(prefix + "e", byte_range=ByteRange(0))

    async def test_range_on_missing_object(self, store: ObjectStore, prefix: str) -> None:
        with pytest.raises(NotFound):
            await store.get(prefix + "nope", byte_range=ByteRange(0, 10))

    async def test_range_large_object_spanning_chunks(
        self, store: ObjectStore, prefix: str
    ) -> None:
        data = payload(3 * 1024 * 1024 + 17, seed=5)
        await store.put(prefix + "chunks", data)
        got = await read(store, prefix + "chunks", ByteRange(1_000_000, 2_500_000))
        assert got == data[1_000_000:2_500_001]

    async def test_invalid_byte_range_values(self) -> None:
        with pytest.raises(InvalidRange):
            ByteRange(-1)
        with pytest.raises(InvalidRange):
            ByteRange(10, 5)

    # -- head, exists, delete ----------------------------------------------------------------

    async def test_head_and_exists(self, store: ObjectStore, prefix: str) -> None:
        assert await store.head(prefix + "x") is None
        assert not await store.exists(prefix + "x")
        await store.put(prefix + "x", b"123")
        head = await store.head(prefix + "x")
        assert head is not None
        assert head.size == 3
        assert await store.exists(prefix + "x")

    async def test_delete_removes_object(self, store: ObjectStore, prefix: str) -> None:
        await store.put(prefix + "d", b"x")
        await store.delete([prefix + "d"])
        assert not await store.exists(prefix + "d")
        with pytest.raises(NotFound):
            await store.get(prefix + "d")

    async def test_delete_is_idempotent(self, store: ObjectStore, prefix: str) -> None:
        await store.delete([prefix + "never-existed"])
        await store.put(prefix + "d", b"x")
        await store.delete([prefix + "d"])
        await store.delete([prefix + "d"])
        await store.delete([])

    async def test_delete_many_with_missing_keys(self, store: ObjectStore, prefix: str) -> None:
        keys = [f"{prefix}k{i}" for i in range(5)]
        for key in keys:
            await store.put(key, b"x")
        await store.delete([keys[0], prefix + "ghost", keys[2], keys[2], keys[4]])
        assert [await store.exists(k) for k in keys] == [False, True, False, True, False]

    async def test_delete_many_over_provider_batch_limit(
        self, store: ObjectStore, prefix: str
    ) -> None:
        keys = [f"{prefix}b/{i:04d}" for i in range(1_100)]  # S3 deletes at most 1000 per call
        for key in keys[:3]:
            await store.put(key, b"x")
        await store.delete(keys)
        assert [item.key async for item in store.list(prefix)] == []

    # -- overwrite, conditional put, copy ----------------------------------------------------

    async def test_overwrite_replaces_content_and_metadata(
        self, store: ObjectStore, prefix: str
    ) -> None:
        key = prefix + "o"
        first = await store.put(key, b"first version", content_type="text/plain")
        second = await store.put(key, b"2nd", content_type="application/octet-stream")
        assert await read(store, key) == b"2nd"
        head = await store.head(key)
        assert head == second
        assert head is not None
        assert head.size == 3
        assert head.content_type == "application/octet-stream"
        assert second.etag != first.etag

    async def test_overwrite_with_shorter_range_read(self, store: ObjectStore, prefix: str) -> None:
        await store.put(prefix + "o", payload(5000))
        await store.put(prefix + "o", b"tiny")
        with pytest.raises(InvalidRange):
            await store.get(prefix + "o", byte_range=ByteRange(100))

    async def test_put_if_absent(self, store: ObjectStore, prefix: str) -> None:
        key = prefix + "once"
        await store.put(key, b"one", if_absent=True)
        with pytest.raises(PreconditionFailed):
            await store.put(key, b"two", if_absent=True)
        assert await read(store, key) == b"one"
        await store.put(key, b"three")  # unconditional puts still overwrite
        assert await read(store, key) == b"three"

    async def test_concurrent_overwrites_are_atomic(self, store: ObjectStore, prefix: str) -> None:
        key = prefix + "race"
        versions = [payload(700_000, seed=i) for i in range(6)]
        async with anyio.create_task_group() as tg:
            for version in versions:
                tg.start_soon(store.put, key, version)
        assert await read(store, key) in versions

    async def test_keys_with_shared_prefix_coexist(self, store: ObjectStore, prefix: str) -> None:
        # "a" and "a/b" can both exist on S3 and GCS, so they must here too.
        await store.put(prefix + "a", b"leaf")
        await store.put(prefix + "a/b", b"nested")
        assert await read(store, prefix + "a") == b"leaf"
        assert await read(store, prefix + "a/b") == b"nested"
        assert [i.key async for i in store.list(prefix)] == [prefix + "a", prefix + "a/b"]

    async def test_copy(self, store: ObjectStore, prefix: str) -> None:
        data = payload(2_000, seed=9)
        await store.put(prefix + "src", data, content_type="image/png")
        info = await store.copy(prefix + "src", prefix + "dst")
        assert info.key == prefix + "dst"
        assert info.size == len(data)
        assert info.content_type == "image/png"
        assert await read(store, prefix + "dst") == data
        assert await read(store, prefix + "src") == data

    async def test_copy_replaces_destination(self, store: ObjectStore, prefix: str) -> None:
        await store.put(prefix + "src", b"new")
        await store.put(prefix + "dst", b"old and longer")
        await store.copy(prefix + "src", prefix + "dst")
        assert await read(store, prefix + "dst") == b"new"

    async def test_copy_missing_source(self, store: ObjectStore, prefix: str) -> None:
        with pytest.raises(NotFound):
            await store.copy(prefix + "ghost", prefix + "dst")
        assert not await store.exists(prefix + "dst")

    # -- listing -----------------------------------------------------------------------------

    async def test_list_by_prefix_sorted(self, store: ObjectStore, prefix: str) -> None:
        names = ["b/2", "a/1", "b/1", "c", "a/2"]
        for name in names:
            await store.put(prefix + name, name.encode())
        await store.put(f"conformance-other/{uuid.uuid4().hex}", b"not mine")
        listed = [item async for item in store.list(prefix)]
        assert [i.key for i in listed] == [prefix + n for n in sorted(names)]
        assert [i.size for i in listed] == [len(n) for n in sorted(names)]
        assert [i.key async for i in store.list(prefix + "b/")] == [prefix + "b/1", prefix + "b/2"]

    async def test_list_prefix_may_end_mid_segment(self, store: ObjectStore, prefix: str) -> None:
        for name in ("photo-1", "photo-2", "video-1"):
            await store.put(prefix + name, b"x")
        assert [i.key async for i in store.list(prefix + "pho")] == [
            prefix + "photo-1",
            prefix + "photo-2",
        ]

    async def test_list_empty_and_missing_prefix(self, store: ObjectStore, prefix: str) -> None:
        assert [i async for i in store.list(prefix)] == []
        page = await store.list_page(prefix)
        assert (page.items, page.next_cursor) == ([], None)

    async def test_list_pagination_walks_every_key_once(
        self, store: ObjectStore, prefix: str
    ) -> None:
        keys = [f"{prefix}k{i:03d}" for i in range(25)]
        for key in reversed(keys):
            await store.put(key, b"x")
        seen: list[str] = []
        cursor: str | None = None
        pages = 0
        while True:
            page = await store.list_page(prefix, cursor=cursor, limit=10)
            assert len(page.items) <= 10
            seen += [item.key for item in page.items]
            pages += 1
            if page.next_cursor is None:
                break
            assert page.items, "a page with a next cursor must not be empty"
            cursor = page.next_cursor
        assert seen == keys
        assert pages == 3

    async def test_list_page_exactly_full_has_no_cursor(
        self, store: ObjectStore, prefix: str
    ) -> None:
        for i in range(4):
            await store.put(f"{prefix}k{i}", b"x")
        page = await store.list_page(prefix, limit=4)
        assert len(page.items) == 4
        assert page.next_cursor is None

    async def test_list_iterator_with_small_pages(self, store: ObjectStore, prefix: str) -> None:
        keys = [f"{prefix}k{i:02d}" for i in range(7)]
        for key in keys:
            await store.put(key, b"x")
        assert [i.key async for i in store.list(prefix, page_size=2)] == keys

    async def test_list_sees_overwrites_and_deletes(self, store: ObjectStore, prefix: str) -> None:
        await store.put(prefix + "a", b"1")
        await store.put(prefix + "b", b"1")
        await store.put(prefix + "a", b"12345")
        await store.delete([prefix + "b"])
        assert [(i.key, i.size) async for i in store.list(prefix)] == [(prefix + "a", 5)]

    async def test_list_rejects_bad_prefix_and_limit(self, store: ObjectStore) -> None:
        with pytest.raises(InvalidKey):
            await store.list_page("../x")
        with pytest.raises(InvalidKey):
            await store.list_page("/x")
        with pytest.raises(ValueError, match="limit"):
            await store.list_page("x/", limit=0)

    # -- multipart ---------------------------------------------------------------------------

    async def test_multipart_happy_path(self, store: ObjectStore, prefix: str) -> None:
        key = prefix + "mp"
        parts_data = [payload(PART, 1), payload(PART, 2), payload(1234, 3)]
        upload_id = await store.create_multipart(key, content_type="video/mp4")
        refs = [
            await store.upload_part(key, upload_id, n, data)
            for n, data in enumerate(parts_data, start=1)
        ]
        assert [r.part_number for r in refs] == [1, 2, 3]
        assert await store.head(key) is None  # nothing visible before completion
        info = await store.complete_multipart(key, upload_id, refs)
        expected = b"".join(parts_data)
        assert (info.key, info.size, info.content_type) == (key, len(expected), "video/mp4")
        assert await read(store, key) == expected
        assert await store.head(key) == info
        # Range reads work across part boundaries.
        got = await read(store, key, ByteRange(PART - 10, PART + 10))
        assert got == expected[PART - 10 : PART + 11]

    async def test_multipart_single_part(self, store: ObjectStore, prefix: str) -> None:
        key = prefix + "one"
        upload_id = await store.create_multipart(key)
        ref = await store.upload_part(key, upload_id, 1, b"just one small part")
        await store.complete_multipart(key, upload_id, [ref])
        assert await read(store, key) == b"just one small part"

    async def test_multipart_parts_uploaded_out_of_order(
        self, store: ObjectStore, prefix: str
    ) -> None:
        key = prefix + "ooo"
        chunks = {1: payload(PART, 11), 2: payload(PART, 12), 3: payload(99, 13)}
        upload_id = await store.create_multipart(key)
        refs: dict[int, PartRef] = {}
        for n in (3, 1, 2):
            refs[n] = await store.upload_part(key, upload_id, n, chunks[n])
        await store.complete_multipart(key, upload_id, [refs[1], refs[2], refs[3]])
        assert await read(store, key) == chunks[1] + chunks[2] + chunks[3]

    async def test_multipart_parts_uploaded_concurrently(
        self, store: ObjectStore, prefix: str
    ) -> None:
        key = prefix + "par"
        chunks = {1: payload(PART, 21), 2: payload(PART, 22), 3: payload(5, 23)}
        upload_id = await store.create_multipart(key)
        refs: dict[int, PartRef] = {}

        async def send(n: int) -> None:
            refs[n] = await store.upload_part(key, upload_id, n, chunks[n])

        async with anyio.create_task_group() as tg:
            for n in chunks:
                tg.start_soon(send, n)
        await store.complete_multipart(key, upload_id, [refs[n] for n in sorted(refs)])
        assert await read(store, key) == chunks[1] + chunks[2] + chunks[3]

    async def test_multipart_with_gaps_in_part_numbers(
        self, store: ObjectStore, prefix: str
    ) -> None:
        key = prefix + "gap"
        upload_id = await store.create_multipart(key)
        a = await store.upload_part(key, upload_id, 2, payload(PART, 1))
        b = await store.upload_part(key, upload_id, 7, b"tail")
        await store.complete_multipart(key, upload_id, [a, b])
        assert await read(store, key) == payload(PART, 1) + b"tail"

    async def test_multipart_reuploading_a_part_replaces_it(
        self, store: ObjectStore, prefix: str
    ) -> None:
        key = prefix + "redo"
        upload_id = await store.create_multipart(key)
        old = await store.upload_part(key, upload_id, 1, b"old")
        new = await store.upload_part(key, upload_id, 1, b"new")
        with pytest.raises(InvalidPart):
            await store.complete_multipart(key, upload_id, [old])
        await store.complete_multipart(key, upload_id, [new])
        assert await read(store, key) == b"new"

    async def test_multipart_replaces_existing_object(
        self, store: ObjectStore, prefix: str
    ) -> None:
        key = prefix + "replace"
        await store.put(key, b"before")
        upload_id = await store.create_multipart(key)
        ref = await store.upload_part(key, upload_id, 1, b"after")
        await store.complete_multipart(key, upload_id, [ref])
        assert await read(store, key) == b"after"

    async def test_multipart_abort(self, store: ObjectStore, prefix: str) -> None:
        key = prefix + "abort"
        upload_id = await store.create_multipart(key)
        ref = await store.upload_part(key, upload_id, 1, b"data")
        await store.abort_multipart(key, upload_id)
        assert await store.head(key) is None
        with pytest.raises(NotFound):
            await store.complete_multipart(key, upload_id, [ref])
        with pytest.raises(NotFound):
            await store.upload_part(key, upload_id, 2, b"late")

    async def test_multipart_abort_is_idempotent(self, store: ObjectStore, prefix: str) -> None:
        key = prefix + "abort2"
        upload_id = await store.create_multipart(key)
        await store.abort_multipart(key, upload_id)
        await store.abort_multipart(key, upload_id)
        await store.abort_multipart(key, "0" * 32)
        await store.abort_multipart(key, "not-an-upload-id")

    async def test_multipart_abort_keeps_existing_object(
        self, store: ObjectStore, prefix: str
    ) -> None:
        key = prefix + "keepme"
        await store.put(key, b"precious")
        upload_id = await store.create_multipart(key)
        await store.upload_part(key, upload_id, 1, b"never lands")
        await store.abort_multipart(key, upload_id)
        assert await read(store, key) == b"precious"

    async def test_multipart_unknown_upload(self, store: ObjectStore, prefix: str) -> None:
        key = prefix + "unknown"
        with pytest.raises(NotFound):
            await store.upload_part(key, "f" * 32, 1, b"x")
        with pytest.raises(NotFound):
            await store.complete_multipart(key, "f" * 32, [PartRef(1, "abc")])
        with pytest.raises(NotFound):
            await store.complete_multipart(key, "../../etc", [PartRef(1, "abc")])

    async def test_multipart_upload_id_is_bound_to_its_key(
        self, store: ObjectStore, prefix: str
    ) -> None:
        upload_id = await store.create_multipart(prefix + "mine")
        with pytest.raises(NotFound):
            await store.upload_part(prefix + "other", upload_id, 1, b"x")
        await store.abort_multipart(prefix + "mine", upload_id)

    async def test_multipart_complete_twice(self, store: ObjectStore, prefix: str) -> None:
        key = prefix + "twice"
        upload_id = await store.create_multipart(key)
        ref = await store.upload_part(key, upload_id, 1, b"x")
        await store.complete_multipart(key, upload_id, [ref])
        with pytest.raises(NotFound):
            await store.complete_multipart(key, upload_id, [ref])

    async def test_multipart_invalid_completions(self, store: ObjectStore, prefix: str) -> None:
        key = prefix + "bad"
        upload_id = await store.create_multipart(key)
        one = await store.upload_part(key, upload_id, 1, payload(PART, 1))
        two = await store.upload_part(key, upload_id, 2, b"tail")
        with pytest.raises(InvalidPart):
            await store.complete_multipart(key, upload_id, [])
        with pytest.raises(InvalidPart):  # descending
            await store.complete_multipart(key, upload_id, [two, one])
        with pytest.raises(InvalidPart):  # duplicate
            await store.complete_multipart(key, upload_id, [one, one])
        with pytest.raises(InvalidPart):  # never uploaded
            await store.complete_multipart(key, upload_id, [one, PartRef(3, one.etag)])
        with pytest.raises(InvalidPart):  # wrong etag
            await store.complete_multipart(key, upload_id, [one, PartRef(2, one.etag)])
        assert await store.head(key) is None
        # A rejected completion leaves the upload usable.
        await store.complete_multipart(key, upload_id, [one, two])
        assert await read(store, key) == payload(PART, 1) + b"tail"

    async def test_multipart_part_number_bounds(self, store: ObjectStore, prefix: str) -> None:
        key = prefix + "bounds"
        upload_id = await store.create_multipart(key)
        for bad in (0, -1, 10_001):
            with pytest.raises(InvalidPart):
                await store.upload_part(key, upload_id, bad, b"x")
        await store.abort_multipart(key, upload_id)

    async def test_incomplete_uploads_are_not_listed(self, store: ObjectStore, prefix: str) -> None:
        key = prefix + "hidden"
        upload_id = await store.create_multipart(key)
        await store.upload_part(key, upload_id, 1, b"x")
        assert [i async for i in store.list(prefix)] == []
        await store.abort_multipart(key, upload_id)

    # -- key validation ----------------------------------------------------------------------

    @pytest.mark.parametrize("bad", BAD_KEYS)
    async def test_bad_keys_are_rejected_everywhere(self, store: ObjectStore, bad: str) -> None:
        with pytest.raises(InvalidKey):
            await store.put(bad, b"x")
        with pytest.raises(InvalidKey):
            await store.get(bad)
        with pytest.raises(InvalidKey):
            await store.head(bad)
        with pytest.raises(InvalidKey):
            await store.exists(bad)
        with pytest.raises(InvalidKey):
            await store.delete([bad])
        with pytest.raises(InvalidKey):
            await store.copy(bad, "conformance/ok")
        with pytest.raises(InvalidKey):
            await store.copy("conformance/ok", bad)
        with pytest.raises(InvalidKey):
            await store.create_multipart(bad)

    async def test_delete_validates_before_deleting(self, store: ObjectStore, prefix: str) -> None:
        await store.put(prefix + "safe", b"x")
        with pytest.raises(InvalidKey):
            await store.delete([prefix + "safe", "../bad"])
        assert await store.exists(prefix + "safe")

    async def test_valid_key_shapes(self, store: ObjectStore, prefix: str) -> None:
        keys = [
            prefix + "o/ab/0190a1b2-c3d4-7e5f-8a9b-0c1d2e3f4a5b",
            prefix + "keys/library_1.json",
            prefix + "meta/instance.json",
            prefix + "a.b-c_d~e=f@g+h,i",
            prefix + ("s" * 200) + "/leaf",
        ]
        for key in keys:
            await store.put(key, key.encode())
        for key in keys:
            assert await read(store, key) == key.encode()
        assert [i.key async for i in store.list(prefix)] == sorted(keys)

    async def test_max_length_key(self, store: ObjectStore, prefix: str) -> None:
        head = prefix + "/".join(["x" * 100] * 9) + "/"
        key = head + "y" * (1024 - len(head))
        assert len(key) == 1024
        await store.put(key, b"long")
        assert await read(store, key) == b"long"
        with pytest.raises(InvalidKey):
            await store.put(key + "z", b"too long")

    # -- presigning --------------------------------------------------------------------------

    async def test_presign_returns_url_or_not_supported(
        self, store: ObjectStore, prefix: str
    ) -> None:
        await store.put(prefix + "p", b"x")
        for call in (
            lambda: store.presign_get(prefix + "p", 60),
            lambda: store.presign_put(prefix + "q", 60, content_type="image/jpeg"),
        ):
            try:
                url = await call()
            except NotSupported:
                continue
            assert url.startswith(("http://", "https://"))
