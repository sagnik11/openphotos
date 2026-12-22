"""Bucket parts of one size (encryption design 7.1 item 2), through the API and Postgres.

The in-memory bucket refuses unequal parts like Cloudflare R2, so every upload of three or more
parts here is also a test of the cut."""

import asyncio
import logging
import random
import uuid
from collections.abc import Sequence

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select, update
from test_uploads_api import decrypt_original
from uploadkit import (
    PART,
    TestStore,
    complete,
    error_code,
    part_of,
    parts_in,
    payload,
    put,
    send_all,
    send_together,
    start,
    upload_row,
)

from openphotos.db.models import Upload, UploadPart
from openphotos.storage import InvalidPart, NotFound, PartRef, PermissionDenied, StorageError
from openphotos.storage.types import ObjectInfo
from openphotos.uploads import service
from openphotos.uploads.runtime import UploadRuntime

pytestmark = pytest.mark.anyio

CHUNK = 64 * 1024


def restart(app: FastAPI, *, wait_s: float = 20.0) -> UploadRuntime:
    """What another process, or this one after a restart, knows about the open sessions."""
    runtime = app.state.uploads = UploadRuntime(app.state.settings)
    runtime.carry_wait_s = wait_s
    return runtime


async def part_rows(app: FastAPI, upload_id: str) -> dict[int, UploadPart]:
    async with app.state.sessionmaker() as db:
        rows = await db.scalars(
            select(UploadPart).where(UploadPart.upload_id == uuid.UUID(upload_id))
        )
        return {row.part_number: row for row in rows}


async def as_old_session(app: FastAPI, upload_id: str) -> None:
    async with app.state.sessionmaker() as db:
        await db.execute(
            update(Upload).where(Upload.id == uuid.UUID(upload_id)).values(bucket_layout=1)
        )
        await db.commit()


async def finish(
    app: FastAPI, api: httpx.AsyncClient, store: TestStore, upload_id: str, data: bytes
) -> None:
    done = await complete(api, upload_id)
    assert done.status_code == 200, done.text
    whole, ranged = await decrypt_original(app, store, done.json()["assetId"])
    assert whole == data and ranged == data[1000:71_000]


@pytest.mark.parametrize(
    ("size", "calls"),
    [
        (2 * PART + 1000, 3),
        (3 * PART, 4),  # an exact multiple: 108 bytes stick out of the last part
        (3 * PART + 1, 4),
        (4 * PART - 100, 5),  # the last part has room for some of the carry, not all of it
        (4 * PART - 200, 4),
    ],
)
async def test_the_cut(
    app: FastAPI, api: httpx.AsyncClient, store: TestStore, size: int, calls: int
) -> None:
    data = payload(size, seed=size)
    upload = await start(api, data)
    assert (await upload_row(app, upload["id"])).bucket_layout == 2
    await send_all(api, upload["id"], data)
    await finish(app, api, store, upload["id"], data)
    assert store.part_calls == list(range(1, calls + 1))


async def test_110_parts_two_at_a_time(
    app: FastAPI, api: httpx.AsyncClient, store: TestStore
) -> None:
    """The .mov file that never finished had 110 parts."""
    app.state.settings.upload_part_size_bytes = CHUNK
    data = payload(109 * CHUNK + 4321, seed=110)
    upload = await start(api, data, name="IMG_7.MOV", mime="video/quicktime")
    assert upload["partCount"] == 110
    sent = await send_together(api, upload["id"], data, range(1, 111), at_once=2, part_size=CHUNK)
    assert {r.status_code for r in sent} == {200}
    await finish(app, api, store, upload["id"], data)


async def test_small_files_are_cut_as_before(
    app: FastAPI, api: httpx.AsyncClient, store: TestStore
) -> None:
    data = payload(2 * PART, seed=2)
    upload = await start(api, data)
    assert (await upload_row(app, upload["id"])).bucket_layout == 1
    await send_all(api, upload["id"], data, order=[2, 1])  # nothing to wait for
    await finish(app, api, store, upload["id"], data)
    assert store.part_calls == [2, 1]


async def test_waiting_parts_do_not_hold_the_slots(
    app: FastAPI, api: httpx.AsyncClient, store: TestStore
) -> None:
    """Last part first, with a single slot: every part waits for the next one to arrive."""
    runtime = restart(app)
    runtime.parts = asyncio.Semaphore(1)
    data = payload(6 * PART + 5, seed=3)
    upload = await start(api, data)
    order = list(range(7, 0, -1))
    async with asyncio.timeout(15):
        sent = await send_together(api, upload["id"], data, order)
    assert {r.status_code for r in sent} == {200}
    assert runtime.carries.waiting == 0
    assert not runtime.parts.locked()
    await finish(app, api, store, upload["id"], data)


async def test_a_part_whose_predecessor_does_not_come_is_sent_again(
    app: FastAPI, api: httpx.AsyncClient, store: TestStore
) -> None:
    runtime = restart(app, wait_s=0.2)
    data = payload(3 * PART + 9, seed=4)
    upload = await start(api, data)
    early = await put(api, upload["id"], 2, part_of(data, 2))
    assert early.status_code == 503 and error_code(early) == "previous_part_missing"
    assert early.headers["Retry-After"] and early.json()["detail"]["partNumber"] == 1
    assert store.part_calls == [] and not runtime.parts.locked()

    runtime.max_waiting = 0  # as many waiting as may: no waiting at all
    runtime.carry_wait_s = 60
    async with asyncio.timeout(10):
        assert (await put(api, upload["id"], 2, part_of(data, 2))).status_code == 503

    await send_all(api, upload["id"], data)
    await finish(app, api, store, upload["id"], data)


async def test_any_process_can_send_the_next_part(
    app: FastAPI, api: httpx.AsyncClient, store: TestStore
) -> None:
    data = payload(4 * PART, seed=5)
    upload = await start(api, data)
    for n in range(1, 5):
        restart(app)
        assert (await put(api, upload["id"], n, part_of(data, n))).status_code == 200
    carries = {n: row.carry for n, row in (await part_rows(app, upload["id"])).items()}
    assert {n: len(c or b"") for n, c in carries.items()} == {1: 108, 2: 108, 3: 108, 4: 108}
    restart(app)
    await finish(app, api, store, upload["id"], data)


async def test_a_waiting_part_sees_what_another_process_stores(
    app: FastAPI, api: httpx.AsyncClient, store: TestStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(service, "CARRY_POLL_S", 0.05)
    data = payload(3 * PART, seed=6)
    upload = await start(api, data)
    here = restart(app)
    second = asyncio.create_task(put(api, upload["id"], 2, part_of(data, 2)))
    async with asyncio.timeout(10):
        while not here.carries.waiting:  # noqa: ASYNC110 - a counter, not an event
            await asyncio.sleep(0.01)
    restart(app)  # part 1 goes through a process that shares only the database
    assert (await put(api, upload["id"], 1, part_of(data, 1))).status_code == 200
    async with asyncio.timeout(10):
        assert (await second).status_code == 200
    await send_all(api, upload["id"], data, order=[3])
    await finish(app, api, store, upload["id"], data)


async def test_a_failed_part_does_not_spoil_the_next_one(
    app: FastAPI, api: httpx.AsyncClient, store: TestStore
) -> None:
    """Part 2 used the carry of a part 1 that never reached the bucket. Part 1 comes again with
    the same bytes, so the same carry."""
    data = payload(3 * PART + 77, seed=7)
    upload = await start(api, data)
    store.fail_parts = 1
    assert (await put(api, upload["id"], 1, part_of(data, 1))).status_code == 503
    assert (await put(api, upload["id"], 2, part_of(data, 2))).status_code == 200
    restart(app)
    await send_all(api, upload["id"], data, order=[1, 3, 4])
    await finish(app, api, store, upload["id"], data)


# --- Sessions that were open during the update ------------------------------------------------


async def test_an_old_session_starts_again_on_a_bucket_that_wants_equal_parts(
    app: FastAPI, api: httpx.AsyncClient, store: TestStore
) -> None:
    data = payload(3 * PART, seed=8)
    upload = await start(api, data)
    await as_old_session(app, upload["id"])
    await send_all(api, upload["id"], data)
    refused = await complete(api, upload["id"])
    assert refused.status_code == 409 and error_code(refused) == "upload_failed"
    assert refused.json()["detail"]["failure"] == "bucket_parts"  # not a changed file
    row = await upload_row(app, upload["id"])
    assert row.state == "failed" and row.cleaned_at is not None
    assert store.open_multiparts() == 0

    fresh = await start(api, data)
    await send_all(api, fresh["id"], data)
    await finish(app, api, store, fresh["id"], data)


async def test_an_old_session_finishes_elsewhere(
    app: FastAPI, api: httpx.AsyncClient, store: TestStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    def anything_goes(_sizes: Sequence[int]) -> None:
        return None

    monkeypatch.setattr("openphotos.storage._common.check_equal_parts", anything_goes)
    data = payload(3 * PART + 5, seed=9)
    upload = await start(api, data)
    await as_old_session(app, upload["id"])
    await send_all(api, upload["id"], data, order=[4, 2, 1, 3])
    await finish(app, api, store, upload["id"], data)


@pytest.mark.parametrize("at", ["part", "complete"])
async def test_parts_of_two_cuts_never_become_one_object(
    app: FastAPI, api: httpx.AsyncClient, at: str
) -> None:
    """The old server took a part of a new session while it was being replaced."""
    data = payload(3 * PART, seed=10)
    upload = await start(api, data)
    await send_all(api, upload["id"], data, order=[1] if at == "part" else None)
    async with app.state.sessionmaker() as db:
        await db.execute(
            update(UploadPart)
            .where(UploadPart.upload_id == uuid.UUID(upload["id"]), UploadPart.part_number == 1)
            .values(carry=None, ciphertext_bytes=UploadPart.ciphertext_bytes + 108)
        )
        await db.commit()
    restart(app)
    if at == "part":
        refused = await put(api, upload["id"], 2, part_of(data, 2))
    else:
        refused = await complete(api, upload["id"])
    assert refused.status_code == 409 and error_code(refused) == "upload_failed"
    assert (await upload_row(app, upload["id"])).state == "failed"


# --- What the bucket's answer means -----------------------------------------------------------


@pytest.mark.parametrize(
    "refusal",
    [
        InvalidPart("S3 complete_multipart failed (HTTP 400, InvalidPart)"),
        StorageError("S3 complete_multipart failed (HTTP 400, InvalidRequest)"),
        PermissionDenied("S3 complete_multipart failed (HTTP 403, AccessDenied)"),
    ],
)
async def test_a_refusal_for_good_is_final(
    app: FastAPI,
    api: httpx.AsyncClient,
    store: TestStore,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    refusal: StorageError,
) -> None:
    async def refuse(*_args: object) -> ObjectInfo:
        raise refusal

    data = payload(3 * PART, seed=11)
    upload = await start(api, data)
    await send_all(api, upload["id"], data)
    with monkeypatch.context() as patch:
        patch.setattr(store, "complete_multipart", refuse)
        with caplog.at_level(logging.WARNING, logger="openphotos.uploads"):
            refused = await complete(api, upload["id"])
    assert refused.status_code == 409 and error_code(refused) == "bucket_refused"
    assert "Retry-After" not in refused.headers
    assert str(refusal) in caplog.text  # with the provider's code
    # Nothing is thrown away: once the bucket is repaired, trying again finishes the upload.
    assert (await upload_row(app, upload["id"])).state == "uploading"
    await finish(app, api, store, upload["id"], data)


async def test_a_multipart_upload_that_is_gone_starts_again(
    app: FastAPI, api: httpx.AsyncClient, store: TestStore
) -> None:
    data = payload(3 * PART, seed=12)
    for sent in ([1], [1, 2, 3]):
        upload = await start(api, data)
        await send_all(api, upload["id"], data, order=sent)
        row = await upload_row(app, upload["id"])
        assert row.multipart_id is not None
        await store.abort_multipart(row.object_key, row.multipart_id)  # a lifecycle rule
        if len(sent) == 1:
            refused = await put(api, upload["id"], 2, part_of(data, 2))
        else:
            refused = await complete(api, upload["id"])
        assert refused.status_code == 409 and error_code(refused) == "upload_failed"


async def test_a_completion_whose_answer_was_lost(
    app: FastAPI, api: httpx.AsyncClient, store: TestStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The bucket assembled the object, and the adapter's own retry finds no upload any more."""
    real = store.complete_multipart

    async def twice(key: str, upload_id: str, parts: Sequence[PartRef]) -> ObjectInfo:
        await real(key, upload_id, parts)
        raise NotFound("S3 complete_multipart failed (HTTP 404, NoSuchUpload)")

    monkeypatch.setattr(store, "complete_multipart", twice)
    data = payload(3 * PART, seed=13)
    upload = await start(api, data)
    await send_all(api, upload["id"], data)
    await finish(app, api, store, upload["id"], data)


async def test_random_orders(app: FastAPI, api: httpx.AsyncClient, store: TestStore) -> None:
    rng = random.Random(14)  # noqa: S311 - test data
    for seed in range(5):
        data = payload(rng.randint(2 * PART + 1, 7 * PART), seed=seed + 100)
        upload = await start(api, data)
        order = list(range(1, parts_in(data) + 1))
        rng.shuffle(order)
        sent = await send_together(api, upload["id"], data, order)
        assert {r.status_code for r in sent} == {200}
        await finish(app, api, store, upload["id"], data)
