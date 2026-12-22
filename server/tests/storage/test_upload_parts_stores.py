"""Encrypted upload parts (``openphotos.crypto.upload``) assembled by every adapter's multipart
upload: parts sent out of order and re-sent assemble into one valid OPHE object, which decrypts
whole and by range, and the bucket holds no plaintext (OP-023, encryption design 7.1).

Runs on MemoryStore, FileStore, moto and MiniGCS everywhere, and on SeaweedFS and fake-gcs-server
when CI configures them. S3 needs 5 MiB for every part but the last, so the S3 and GCS cases use
5 MiB parts (80 chunks): the ciphertext parts are then not multiples of 256 KiB, which is the case
design 7.1 item 7 worried about for GCS. The compose-based GCS adapter accepts them as they are.

Cloudflare R2 also wants all parts but the last to have one size. MemoryStore insists on that, and
the S3 stores do here (``StrictS3``), because moto and SeaweedFS take any sizes.
"""

import hashlib
import os
import random
from collections.abc import Iterator, Sequence
from pathlib import Path

import pytest
from mini_gcs import BUCKET, MiniGCS
from test_s3store import external_config as s3_external_config
from test_s3store import moto_config, moto_endpoint  # noqa: F401 - fixture

from openphotos.crypto import EncryptedStore, Expect, Kek, KekKind, Role
from openphotos.crypto.store import CONTENT_TYPE
from openphotos.crypto.upload import PartPlan, PartRecord, PartSealer, new_upload_header
from openphotos.ids import uuid7
from openphotos.storage import (
    ByteRange,
    FileStore,
    GCSConfig,
    GCSStore,
    InvalidPart,
    MemoryStore,
    ObjectStore,
    PartRef,
    RetryPolicy,
    S3Store,
)
from openphotos.storage._common import check_equal_parts
from openphotos.storage.types import ObjectInfo

pytestmark = pytest.mark.anyio

FAST = RetryPolicy(attempts=2, base_delay_s=0.0, max_delay_s=0.0, jitter=0.0)
SMALL_PART = 2 * 64 * 1024
S3_PART = 5 * 1024 * 1024
CANARY = b"OPENPHOTOS-UPLOAD-CANARY-7f3a9c"


class StrictS3(S3Store):
    """S3 with R2's rule for the sizes of the parts."""

    sizes: dict[tuple[str, int], int]

    async def upload_part(self, key: str, upload_id: str, part_number: int, body: bytes) -> PartRef:
        self.__dict__.setdefault("sizes", {})[(upload_id, part_number)] = len(body)
        return await super().upload_part(key, upload_id, part_number, body)

    async def complete_multipart(
        self, key: str, upload_id: str, parts: Sequence[PartRef]
    ) -> ObjectInfo:
        check_equal_parts([self.sizes[(upload_id, p.part_number)] for p in parts])
        return await super().complete_multipart(key, upload_id, parts)


class Ledger:
    def __init__(self) -> None:
        self.records: dict[int, PartRecord] = {}

    async def record_once(self, part_number: int, record: PartRecord) -> PartRecord:
        return self.records.setdefault(part_number, record)


@pytest.fixture(scope="module")
def mini_gcs() -> Iterator[MiniGCS]:
    with MiniGCS() as gcs:
        yield gcs


def _plaintext(size: int) -> bytes:
    data = bytearray(random.Random(size).randbytes(size))  # noqa: S311 - test data
    for offset in range(0, size - len(CANARY), 300_007):
        data[offset : offset + len(CANARY)] = CANARY
    return bytes(data)


async def upload_encrypted(
    store: ObjectStore, data: bytes, part_size: int, *, equal_parts: bool = True
) -> tuple[str, bytes, Kek, Expect]:
    """Send ``data`` as encrypted parts in shuffled order, one part twice, and complete."""
    library_id = uuid7()
    kek = Kek(KekKind.LIBRARY, library_id, 1, os.urandom(32))
    object_id = uuid7()
    key = f"o/{object_id.hex[-2:]}/{object_id}"
    header = new_upload_header(kek, object_id=object_id)
    expect = Expect.for_kek(kek, role=Role.ORIGINAL, object_id=object_id)
    plan = PartPlan(len(data), part_size, equal_parts=equal_parts)
    ledger = Ledger()
    upload_id = await store.create_multipart(key, content_type=CONTENT_TYPE)
    order = list(range(1, plan.part_count + 1))
    random.Random(len(data)).shuffle(order)  # noqa: S311 - test data
    order.append(order[0])  # a re-send: identical bytes, identical ciphertext
    etags: dict[int, str] = {}

    async def seal(n: int) -> bytes:
        # Every request builds its own sealer from the stored header, as the API does.
        sealer = PartSealer(header, kek, expect, plan)
        start = plan.part_offset(n)
        claim = sealer.claim(n, data[start : start + plan.part_length(n)])
        return sealer.seal(await sealer.commit(claim, ledger))

    carries = {n: plan.carry(n, await seal(n)) for n in range(1, plan.part_count + 1)}
    for n in order:
        content = plan.bucket_part(n, carries.get(n - 1, b""), await seal(n))
        ref = await store.upload_part(key, upload_id, n, content)
        assert etags.setdefault(n, ref.etag) == ref.etag
    if carries[plan.part_count]:
        n = plan.bucket_part_count
        etags[n] = (await store.upload_part(key, upload_id, n, carries[plan.part_count])).etag
    info = await store.complete_multipart(
        key, upload_id, [PartRef(n, etags[n]) for n in sorted(etags)]
    )
    assert info.size == plan.ciphertext_bytes
    return key, header, kek, expect


async def check_roundtrip(store: ObjectStore, data: bytes, part_size: int) -> str:
    key, header, kek, expect = await upload_encrypted(store, data, part_size)
    enc = EncryptedStore(store)
    whole = b"".join(
        [
            p
            async for p in await enc.get(
                key, kek=kek, expect=expect, header=header, plaintext_bytes=len(data)
            )
        ]
    )
    assert hashlib.sha256(whole).digest() == hashlib.sha256(data).digest()
    # Recovery mode: the header read from the bucket.
    recovered = b"".join(
        [
            p
            async for p in await enc.get(
                key, kek=kek, expect=expect, header=None, plaintext_bytes=None
            )
        ]
    )
    assert recovered == data
    for a, b in [(0, 99), (part_size - 10, part_size + 10), (len(data) - 5, len(data) - 1)]:
        got = b"".join(
            [
                p
                async for p in await enc.get_range(
                    key,
                    ByteRange(a, b),
                    kek=kek,
                    expect=expect,
                    header=header,
                    plaintext_bytes=len(data),
                )
            ]
        )
        assert got == data[a : b + 1]
    return key


# Three parts, the 110 of the video that never finished, a whole number of parts, one byte more.
SIZES = [2 * SMALL_PART + 1000, 109 * SMALL_PART + 333, 3 * SMALL_PART, 3 * SMALL_PART + 1]


@pytest.mark.parametrize("size", SIZES)
async def test_memory_store(size: int) -> None:
    await check_roundtrip(MemoryStore(), _plaintext(size), SMALL_PART)


@pytest.mark.parametrize("size", SIZES)
async def test_parts_as_the_client_sends_them_are_refused(size: int) -> None:
    """How uploads were cut before: the header makes part 1 longer than the others."""
    with pytest.raises(InvalidPart, match="same size"):
        await upload_encrypted(MemoryStore(), _plaintext(size), SMALL_PART, equal_parts=False)


async def test_two_parts_need_no_other_cut() -> None:
    for size in (1, SMALL_PART, SMALL_PART + 1, 2 * SMALL_PART):
        await upload_encrypted(MemoryStore(), _plaintext(size), SMALL_PART, equal_parts=False)


async def test_file_store_holds_no_plaintext(tmp_path: Path) -> None:
    data = _plaintext(4 * SMALL_PART + 77)
    store = FileStore(tmp_path)
    await check_roundtrip(store, data, SMALL_PART)
    assert_no_plaintext(tmp_path, data)


def assert_no_plaintext(root: Path, data: bytes) -> None:
    windows = {data[i : i + 32] for i in range(0, len(data) - 32, 997)}
    files = [path for path in root.rglob("*") if path.is_file()]
    assert files
    for path in files:
        content = path.read_bytes()
        assert CANARY not in content, path
        assert hashlib.sha256(data).digest() not in content
        assert not any(w in content for w in windows), path


async def test_moto_s3(moto_endpoint: str) -> None:  # noqa: F811
    async with StrictS3(moto_config(moto_endpoint), retry_policy=FAST) as store:
        await check_roundtrip(store, _plaintext(2 * S3_PART + 1000), S3_PART)
        await check_roundtrip(store, _plaintext(3 * S3_PART), S3_PART)  # and a part of 108 bytes


async def test_mini_gcs(mini_gcs: MiniGCS) -> None:
    config = GCSConfig(bucket=BUCKET, endpoint_url=mini_gcs.url)
    async with GCSStore(config, retry_policy=FAST) as store:
        await check_roundtrip(store, _plaintext(2 * S3_PART + 1000), S3_PART)


async def test_external_s3() -> None:
    async with StrictS3(s3_external_config(), retry_policy=FAST) as store:
        key = await check_roundtrip(store, _plaintext(2 * S3_PART + 1000), S3_PART)
        await store.delete([key])


async def test_external_gcs() -> None:
    from test_gcsstore import external_config as gcs_external_config

    async with GCSStore(gcs_external_config(), retry_policy=FAST) as store:
        key = await check_roundtrip(store, _plaintext(2 * S3_PART + 1000), S3_PART)
        await store.delete([key])
