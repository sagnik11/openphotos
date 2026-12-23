"""/api/uploads against Postgres (OP-023): resumable sessions, the write-ahead part hash,
de-duplication, completion, abort, expiry, limits and isolation between users."""

import asyncio
import hashlib
import logging
import random
import tracemalloc
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import func, select, text, update
from uploadkit import (
    CANARY,
    PART,
    Actor,
    SinkStore,
    TestStore,
    complete,
    create,
    error_code,
    part_of,
    payload,
    put,
    put_then_disconnect,
    send_all,
    send_together,
    sha,
    start,
    upload_file,
    upload_row,
)

from openphotos.crypto import EncryptedStore, Expect, Header, KekKind, Role
from openphotos.db.models import Asset, Job, StoredObject, Upload, UploadPart
from openphotos.jobs import queue
from openphotos.jobs.registry import JobContext, load_handlers
from openphotos.jobs.wake import WAKE_HEADER
from openphotos.keys.keyring import Keyring
from openphotos.keys.sql import SqlKeyRepository
from openphotos.storage import ByteRange
from openphotos.storage.factory import StorageConfigError, StorageNotConfigured
from openphotos.storage.saved import CredentialsUnreadable
from openphotos.uploads import service
from openphotos.uploads.runtime import UploadRuntime

pytestmark = pytest.mark.anyio


async def count(app: FastAPI, model: type, *where: Any) -> int:
    async with app.state.sessionmaker() as db:
        return int(await db.scalar(select(func.count()).select_from(model).where(*where)) or 0)


async def decrypt_original(app: FastAPI, store: TestStore, asset_id: str) -> tuple[bytes, bytes]:
    """The stored original decrypted through the database row: whole, and bytes 1000-70999."""
    async with app.state.sessionmaker() as db:
        obj = await db.scalar(
            select(StoredObject).where(StoredObject.asset_id == uuid.UUID(asset_id))
        )
        assert obj is not None and obj.role == "original"
        kek = await app.state.keyring.library_kek(
            SqlKeyRepository(db), obj.library_id, obj.library_key_version
        )
    expect = Expect(Role.ORIGINAL, obj.library_id, obj.id, obj.library_key_version, KekKind.LIBRARY)
    enc = EncryptedStore(store)
    whole = b"".join(
        [
            p
            async for p in await enc.get(
                obj.key,
                kek=kek,
                expect=expect,
                header=obj.crypto_header,
                plaintext_bytes=obj.plaintext_bytes,
            )
        ]
    )
    ranged = b"".join(
        [
            p
            async for p in await enc.get_range(
                obj.key,
                ByteRange(1000, 70_999),
                kek=kek,
                expect=expect,
                header=obj.crypto_header,
                plaintext_bytes=obj.plaintext_bytes,
            )
        ]
    )
    return whole, ranged


async def run_stage(app: FastAPI, store: TestStore, stage: str) -> int:
    """Claim and run every due job of ``stage`` the way the worker does. Returns how many ran."""
    spec = load_handlers()[stage]
    ran = 0
    while True:
        async with app.state.sessionmaker() as db:
            jobs = await queue.claim(
                db,
                worker_id="test",
                stages=[stage],
                now=datetime.now(UTC) + timedelta(days=30),
                batch=1,
            )
            await db.commit()
        if not jobs:
            return ran
        async with app.state.sessionmaker() as db:
            ctx = JobContext(
                job=jobs[0],
                session=db,
                settings=app.state.settings,
                keyring=app.state.keyring,
                log=logging.LoggerAdapter(logging.getLogger("test")),
                _store=lambda: store,
            )
            await spec.handler(ctx)
            await queue.complete(db, jobs[0].id, "test")
            await db.commit()
            await ctx.settle(committed=True)
        ran += 1


# --- Happy paths ------------------------------------------------------------------------------


async def test_many_parts_out_of_order(
    app: FastAPI, api: httpx.AsyncClient, store: TestStore, actor: Actor
) -> None:
    data = payload(7 * PART + 4321, seed=1)
    upload = await start(api, data, name="IMG_0001.JPG", lastModified="2024-05-01T10:00:00Z")
    assert upload["partSize"] == PART and upload["partCount"] == 8
    assert upload["state"] == "uploading" and upload["kind"] == "photo"
    order = list(range(1, 9))
    random.Random(3).shuffle(order)  # noqa: S311 - test data
    responses = await send_together(api, upload["id"], data, order)
    for n, response in zip(order, responses, strict=True):
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["partNumber"] == n
        assert body["size"] == len(part_of(data, n))
        assert body["sha256"] == sha(part_of(data, n))
        assert body["alreadyStored"] is False
    status = (await api.get(f"/api/uploads/{upload['id']}")).json()
    assert status["receivedParts"] == list(range(1, 9))
    assert status["receivedBytes"] == len(data)

    response = await complete(api, upload["id"])
    assert response.status_code == 200, response.text
    result = response.json()
    assert WAKE_HEADER not in response.headers  # only for a worker that sleeps
    assert result["state"] == "complete" and result["duplicate"] is False
    asset_id = result["assetId"]

    async with app.state.sessionmaker() as db:
        asset = await db.get(Asset, uuid.UUID(asset_id))
        assert asset is not None
        assert (asset.sha256, asset.bytes, asset.kind, asset.mime, asset.is_raw) == (
            sha(data),
            len(data),
            "photo",
            "image/jpeg",
            False,
        )
        assert asset.file_name == "IMG_0001.JPG"
        assert asset.uploaded_by == actor.user_id
        assert asset.taken_at_local is None  # unresolved until the metadata stage
        obj = await db.scalar(select(StoredObject).where(StoredObject.asset_id == asset.id))
        row = await db.scalar(select(Upload).where(Upload.id == uuid.UUID(upload["id"])))
        assert obj is not None and row is not None
        assert obj.id == row.object_id and obj.key == row.object_key
        assert obj.crypto_header == row.crypto_header
        assert Header.parse(obj.crypto_header).object_id == obj.id
        assert obj.plaintext_bytes == len(data)
        assert obj.bytes == len(data) + 108 + 16 * (-(-len(data) // 65536))
        assert row.state == "complete" and row.outcome == "created" and row.sha256 == sha(data)
        jobs = {j.stage: j for j in await db.scalars(select(Job).where(Job.asset_id == asset.id))}
    assert set(jobs) == {"metadata", "thumb"}
    assert jobs["metadata"].priority == queue.PRIORITY_FRESH
    assert jobs["thumb"].priority == queue.PRIORITY_FRESH
    assert jobs["metadata"].payload["client_modified_at"] == "2024-05-01T10:00:00+00:00"

    whole, ranged = await decrypt_original(app, store, asset_id)
    assert whole == data
    assert ranged == data[1000:71_000]
    assert store.open_multiparts() == 0

    # No plaintext in the bucket: no canary, no hash, no 32-byte window of the file.
    windows = {data[i : i + 32] for i in range(0, len(data) - 32, 1009)}
    copies = {store.get_bytes(o.key) async for o in store.list() if not o.key.startswith("o/")}
    assert len(copies) == 2  # the library key and the instance marker
    for blob in store.everything():
        assert blob[:4] == b"OPHE" or blob in copies
        assert CANARY not in blob
        assert hashlib.sha256(data).digest() not in blob and sha(data).encode() not in blob
        assert not any(w in blob for w in windows)

    # Completing again is safe and gives the same answer.
    again = await complete(api, upload["id"])
    assert again.status_code == 200 and again.json()["assetId"] == asset_id


async def test_in_order_parts_are_hashed_without_reading_back(
    app: FastAPI, api: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def no_read_back(*_args: object) -> str:
        raise AssertionError("the running hash should have been used")

    monkeypatch.setattr(service, "plaintext_sha256", no_read_back)
    data = payload(3 * PART + 1, seed=2)
    response = await upload_file(
        api, data, name="clip.mov", mime="video/quicktime", lastModified=1714557600000
    )
    assert response.status_code == 200, response.text
    async with app.state.sessionmaker() as db:
        jobs = list(
            await db.scalars(
                select(Job).where(Job.asset_id == uuid.UUID(response.json()["assetId"]))
            )
        )
    stages = {(j.stage, j.priority) for j in jobs}
    metadata = next(j for j in jobs if j.stage == "metadata")
    # File.lastModified (Unix ms) arrives as the metadata stage's ISO 8601 fallback.
    assert metadata.payload["client_modified_at"] == "2024-05-01T10:00:00+00:00"
    assert stages == {
        ("metadata", queue.PRIORITY_FRESH),
        ("thumb", queue.PRIORITY_FRESH),
        ("video", queue.PRIORITY_VIDEO),
    }


async def test_parallel_parts(app: FastAPI, api: httpx.AsyncClient, store: TestStore) -> None:
    data = payload(9 * PART + 17, seed=3)
    upload = await start(api, data, name="RAW_1.CR3", mime="")
    results = await asyncio.gather(
        *(put(api, upload["id"], n, part_of(data, n)) for n in range(1, 11))
    )
    assert [r.status_code for r in results] == [200] * 10
    response = await complete(api, upload["id"])
    assert response.status_code == 200, response.text
    async with app.state.sessionmaker() as db:
        asset = await db.get(Asset, uuid.UUID(response.json()["assetId"]))
        assert asset is not None and asset.is_raw and asset.kind == "photo"
        assert asset.mime == "image/x-canon-cr3"
    whole, _ = await decrypt_original(app, store, response.json()["assetId"])
    assert whole == data


async def test_completing_again_restarts_a_check_that_ran_out_of_tries(
    app: FastAPI, api: httpx.AsyncClient, store: TestStore
) -> None:
    app.state.settings.upload_inline_verify_max_bytes = 0
    data = payload(2 * PART + 9, seed=44)
    upload = await start(api, data)
    await send_all(api, upload["id"], data)
    app.state.uploads = UploadRuntime(app.state.settings)
    assert (await complete(api, upload["id"])).status_code == 202

    async def jobs() -> list[str]:
        async with app.state.sessionmaker() as db:
            query = select(Job.status).where(Job.stage == service.STAGE_VERIFY).order_by(Job.id)
            return list(await db.scalars(query))

    assert (await complete(api, upload["id"])).status_code == 202
    assert await jobs() == ["queued"]  # one is enough
    async with app.state.sessionmaker() as db:
        await db.execute(update(Job).where(Job.stage == service.STAGE_VERIFY).values(status="dead"))
        await db.commit()
    assert (await complete(api, upload["id"])).status_code == 202
    assert await jobs() == ["dead", "queued"]
    assert await run_stage(app, store, service.STAGE_VERIFY) == 1
    status = (await api.get(f"/api/uploads/{upload['id']}")).json()
    assert status["state"] == "complete" and status["assetId"]


async def test_large_file_is_verified_by_a_job(
    app: FastAPI, api: httpx.AsyncClient, store: TestStore
) -> None:
    app.state.settings.upload_inline_verify_max_bytes = 0
    data = payload(4 * PART + 9, seed=4)
    upload = await start(api, data)
    await send_all(api, upload["id"], data)
    app.state.uploads = UploadRuntime(app.state.settings)  # a restart: the running hash is gone
    response = await complete(api, upload["id"])
    assert response.status_code == 202, response.text
    assert response.json()["state"] == "verifying"
    assert (await api.get(f"/api/uploads/{upload['id']}")).json()["state"] == "verifying"
    assert (await complete(api, upload["id"])).status_code == 202  # repeatable

    assert await run_stage(app, store, service.STAGE_VERIFY) == 1
    status = (await api.get(f"/api/uploads/{upload['id']}")).json()
    assert status["state"] == "complete" and status["assetId"]
    whole, _ = await decrypt_original(app, store, status["assetId"])
    assert whole == data


# --- Resume, re-send and the write-ahead hash -------------------------------------------------


async def test_resume_after_a_disconnect_mid_part(
    app: FastAPI, api: httpx.AsyncClient, store: TestStore
) -> None:
    data = payload(3 * PART + 99, seed=5)
    upload = await start(api, data)
    assert (await put(api, upload["id"], 1, part_of(data, 1))).status_code == 200
    messages = await put_then_disconnect(
        app, upload["id"], 2, part_of(data, 2)[: PART // 2], declared=PART
    )
    statuses = [m["status"] for m in messages if m["type"] == "http.response.start"]
    assert statuses in ([], [400])
    # Nothing was recorded for the broken part: the page reloads and asks what arrived.
    status = (await api.get(f"/api/uploads/{upload['id']}")).json()
    assert status["receivedParts"] == [1] and status["receivedBytes"] == PART
    assert await count(app, UploadPart, UploadPart.upload_id == uuid.UUID(upload["id"])) == 1
    listed = (await api.get("/api/uploads")).json()
    assert [u["id"] for u in listed] == [upload["id"]]

    await send_all(api, upload["id"], data, order=[2, 3, 4])
    response = await complete(api, upload["id"])
    assert response.status_code == 200, response.text
    whole, _ = await decrypt_original(app, store, response.json()["assetId"])
    assert whole == data


async def test_short_body_records_nothing(app: FastAPI, api: httpx.AsyncClient) -> None:
    data = payload(2 * PART, seed=6)
    upload = await start(api, data)
    wrong = await put(api, upload["id"], 1, part_of(data, 1)[:-1])
    assert wrong.status_code == 400 and error_code(wrong) == "part_size_invalid"
    assert wrong.json()["detail"]["expectedBytes"] == PART
    assert await count(app, UploadPart) == 0


async def test_identical_resend_is_idempotent(
    app: FastAPI, api: httpx.AsyncClient, store: TestStore
) -> None:
    data = payload(2 * PART + 5, seed=7)
    upload = await start(api, data)
    first = await put(api, upload["id"], 1, part_of(data, 1))
    again = await put(api, upload["id"], 1, part_of(data, 1))
    assert first.status_code == again.status_code == 200
    assert again.json()["alreadyStored"] is True
    assert again.json()["sha256"] == first.json()["sha256"]
    assert store.part_calls == [1]  # the re-send wrote nothing
    assert await count(app, UploadPart) == 1
    await send_all(api, upload["id"], data)
    assert (await complete(api, upload["id"])).status_code == 200


async def test_conflicting_resend_is_refused_and_invalidates(
    app: FastAPI, api: httpx.AsyncClient, store: TestStore
) -> None:
    data = payload(3 * PART, seed=8)
    upload = await start(api, data)
    await send_all(api, upload["id"], data, order=[1, 2])
    row = await upload_row(app, upload["id"])
    calls_before = list(store.part_calls)

    changed = bytearray(part_of(data, 2))
    changed[100] ^= 0x01
    response = await put(api, upload["id"], 2, bytes(changed))
    assert response.status_code == 409, response.text
    assert error_code(response) == "part_mismatch"
    assert response.json()["detail"]["partNumber"] == 2
    assert store.part_calls == calls_before  # never encrypted, never sent

    after = await upload_row(app, upload["id"])
    assert after.state == "failed" and after.failure == "part_mismatch"
    assert after.cleaned_at is not None
    assert store.open_multiparts() == 0  # the session's parts are gone from the bucket
    async with app.state.sessionmaker() as db:
        part2 = await db.get(UploadPart, (uuid.UUID(upload["id"]), 2))
        assert (
            part2 is not None and bytes(part2.sha256) == hashlib.sha256(part_of(data, 2)).digest()
        )

    for request in (
        put(api, upload["id"], 3, part_of(data, 3)),
        put(api, upload["id"], 2, part_of(data, 2)),  # even the original bytes
        complete(api, upload["id"]),
    ):
        refused = await request
        assert refused.status_code == 409 and error_code(refused) == "upload_failed"
    status = (await api.get(f"/api/uploads/{upload['id']}")).json()
    assert status["state"] == "failed" and status["failure"] == "part_mismatch"

    # Starting over gives a new object id and a new data key.
    fresh = await start(api, data)
    fresh_row = await upload_row(app, fresh["id"])
    assert fresh_row.object_id != row.object_id
    assert (
        Header.parse(fresh_row.crypto_header).wrapped_dek
        != Header.parse(row.crypto_header).wrapped_dek
    )
    await send_all(api, fresh["id"], data)
    assert (await complete(api, fresh["id"])).status_code == 200


async def test_hash_is_recorded_before_the_bucket_write(
    app: FastAPI, api: httpx.AsyncClient, store: TestStore
) -> None:
    """A bucket failure after the write-ahead record: the same bytes can be re-sent, different
    bytes cannot (the provider may already have seen the first ciphertext)."""
    data = payload(2 * PART, seed=9)
    upload = await start(api, data)
    store.fail_parts = 1
    failed = await put(api, upload["id"], 1, part_of(data, 1))
    assert failed.status_code == 503 and error_code(failed) == "storage_unavailable"
    assert failed.headers["Retry-After"]
    assert (await api.get(f"/api/uploads/{upload['id']}")).json()["receivedParts"] == []
    assert await count(app, UploadPart) == 1  # recorded before the write

    other = bytes(b ^ 0xFF for b in part_of(data, 1))
    refused = await put(api, upload["id"], 1, other)
    assert refused.status_code == 409 and error_code(refused) == "part_mismatch"
    assert store.part_calls == [1]


async def test_a_bucket_failure_is_logged_with_its_reason(
    api: httpx.AsyncClient, store: TestStore, caplog: pytest.LogCaptureFixture
) -> None:
    data = payload(PART, seed=9)
    upload = await start(api, data)
    store.fail_parts = 1
    with caplog.at_level(logging.WARNING, logger="openphotos.uploads"):
        assert (await put(api, upload["id"], 1, data)).status_code == 503
    assert "StorageUnavailable: injected failure" in caplog.text


class NoStore:
    """Stands in for ``app.state.storage``: opening the bucket connection fails."""

    def __init__(self, exc: Exception) -> None:
        self.exc = exc

    async def get(self, _db: object) -> TestStore:
        raise self.exc

    async def aclose(self) -> None:
        pass


@pytest.mark.parametrize(
    ("exc", "code", "state"),
    [
        (StorageNotConfigured("no bucket"), "storage_not_configured", "not_connected"),
        (CredentialsUnreadable(), "credentials_unreadable", "unreadable"),
        (StorageConfigError("bad settings"), "storage_unavailable", "unreadable"),
    ],
)
async def test_why_there_is_no_bucket(
    app: FastAPI, api: httpx.AsyncClient, exc: Exception, code: str, state: str
) -> None:
    """ "No bucket yet" is not the same as "a bucket that cannot be opened", before an upload
    (the library summary) and when one is tried."""
    assert (await api.get("/api/library")).json()["storage"] == "connected"
    app.state.store = None
    app.state.storage = NoStore(exc)
    assert (await api.get("/api/library")).json()["storage"] == state
    refused = await create(api, payload(PART))
    assert refused.status_code == 503 and error_code(refused) == code
    assert refused.headers["Retry-After"]


async def test_resend_after_bucket_failure_succeeds(
    app: FastAPI, api: httpx.AsyncClient, store: TestStore
) -> None:
    data = payload(2 * PART, seed=10)
    upload = await start(api, data)
    store.fail_parts = 1
    assert (await put(api, upload["id"], 1, part_of(data, 1))).status_code == 503
    ok = await put(api, upload["id"], 1, part_of(data, 1))
    assert ok.status_code == 200 and ok.json()["alreadyStored"] is False
    await send_all(api, upload["id"], data, order=[2])
    response = await complete(api, upload["id"])
    assert response.status_code == 200
    whole, _ = await decrypt_original(app, store, response.json()["assetId"])
    assert whole == data


async def test_concurrent_conflicting_parts_one_wins(
    app: FastAPI, api: httpx.AsyncClient, store: TestStore
) -> None:
    data = payload(2 * PART, seed=11)
    upload = await start(api, data)
    other = bytes(b ^ 0x0F for b in part_of(data, 1))
    results = await asyncio.gather(
        put(api, upload["id"], 1, part_of(data, 1)), put(api, upload["id"], 1, other)
    )
    codes = [error_code(r) if r.status_code != 200 else "ok" for r in results]
    # Exactly one body was recorded; the other is refused and cancels the session. The winner
    # gets 200, or loses its store to the cancellation (409 upload_failed, 503).
    assert codes.count("part_mismatch") == 1, codes
    assert all(c in ("ok", "part_mismatch", "upload_failed", "storage_unavailable") for c in codes)
    assert store.part_calls.count(1) <= 1
    assert await count(app, UploadPart) == 1
    assert (await upload_row(app, upload["id"])).state == "failed"


# --- De-duplication and hashes ----------------------------------------------------------------


async def test_dedupe_before_upload(app: FastAPI, api: httpx.AsyncClient) -> None:
    data = payload(PART + 3, seed=12)
    first = await upload_file(api, data)
    asset_id = first.json()["assetId"]
    uploads_before = await count(app, Upload)

    again = await create(api, data, name="copy.jpg")
    assert again.status_code == 200, again.text
    assert again.json() == {
        "duplicate": True,
        "restored": False,
        "assetId": asset_id,
        "upload": None,
    }
    assert await count(app, Upload) == uploads_before

    check = await api.post("/api/uploads/check", json={"sha256": [sha(data).upper(), "0" * 64]})
    assert check.status_code == 200
    assert check.json() == {"known": {sha(data): asset_id}}


async def test_dedupe_after_upload_removes_the_new_object(
    app: FastAPI, api: httpx.AsyncClient, store: TestStore
) -> None:
    data = payload(2 * PART + 1, seed=13)
    first = await upload_file(api, data, declare=False)
    assert first.status_code == 200 and first.json()["duplicate"] is False

    upload = await start(api, data, declare=False, name="again.jpg")
    await send_all(api, upload["id"], data)
    response = await complete(api, upload["id"])
    assert response.status_code == 200, response.text
    assert response.json() == {
        "state": "complete",
        "assetId": first.json()["assetId"],
        "duplicate": True,
        "restored": False,
    }
    row = await upload_row(app, upload["id"])
    assert row.outcome == "duplicate" and row.cleaned_at is not None
    assert not store.has(row.object_key)
    assert await count(app, StoredObject) == 1
    assert await count(app, Asset) == 1


async def test_hash_mismatch_on_complete(
    app: FastAPI, api: httpx.AsyncClient, store: TestStore
) -> None:
    data = payload(2 * PART, seed=14)
    upload = await start(api, data, sha256="ab" * 32)
    await send_all(api, upload["id"], data)
    response = await complete(api, upload["id"])
    assert response.status_code == 409 and error_code(response) == "hash_mismatch"
    row = await upload_row(app, upload["id"])
    assert row.state == "failed" and row.failure == "hash_mismatch" and row.sha256 == sha(data)
    assert not store.has(row.object_key)
    assert await count(app, Asset) == 0 and await count(app, StoredObject) == 0


async def test_parts_missing(api: httpx.AsyncClient) -> None:
    data = payload(3 * PART, seed=15)
    upload = await start(api, data)
    await send_all(api, upload["id"], data, order=[1])
    response = await complete(api, upload["id"])
    assert response.status_code == 409 and error_code(response) == "parts_missing"
    assert response.json()["detail"]["missingParts"] == [2, 3]


# --- Abort and expiry -------------------------------------------------------------------------


async def test_abort_cleans_up_the_multipart_upload(
    app: FastAPI, api: httpx.AsyncClient, store: TestStore
) -> None:
    data = payload(2 * PART, seed=16)
    upload = await start(api, data)
    await send_all(api, upload["id"], data, order=[1])
    assert store.open_multiparts() == 1
    response = await api.delete(f"/api/uploads/{upload['id']}")
    assert response.status_code == 204
    assert store.open_multiparts() == 0
    row = await upload_row(app, upload["id"])
    assert row.state == "aborted" and row.cleaned_at is not None
    refused = await put(api, upload["id"], 2, part_of(data, 2))
    assert refused.status_code == 409 and error_code(refused) == "upload_not_active"
    assert (await api.delete(f"/api/uploads/{upload['id']}")).status_code == 204

    done = await upload_file(api, payload(10, seed=17))
    assert done.status_code == 200
    rows = await api.get("/api/uploads")
    assert rows.json() == []


async def test_failed_cleanup_is_retried_by_a_job(
    app: FastAPI, api: httpx.AsyncClient, store: TestStore
) -> None:
    data = payload(PART + 1, seed=18)
    await upload_file(api, data)
    upload = await start(api, data, declare=False, name="dup.jpg")
    await send_all(api, upload["id"], data)
    store.fail_deletes = 1
    assert (await complete(api, upload["id"])).json()["duplicate"] is True
    row = await upload_row(app, upload["id"])
    assert row.cleaned_at is None and store.has(row.object_key)
    assert await run_stage(app, store, service.STAGE_CLEANUP) >= 1
    row = await upload_row(app, upload["id"])
    assert row.cleaned_at is not None and not store.has(row.object_key)


async def test_expiry_is_cleaned_up_by_the_queue(
    app: FastAPI, api: httpx.AsyncClient, store: TestStore
) -> None:
    data = payload(2 * PART, seed=19)
    upload = await start(api, data)
    await send_all(api, upload["id"], data, order=[1])
    row = await upload_row(app, upload["id"])
    async with app.state.sessionmaker() as db:
        job = await db.scalar(select(Job).where(Job.stage == service.STAGE_CLEANUP))
        assert job is not None and job.payload == {"uploadId": upload["id"]}
        assert job.run_after >= row.expires_at
        assert row.expires_at - row.created_at == timedelta(days=7)
        await db.execute(
            update(Upload)
            .where(Upload.id == row.id)
            .values(expires_at=datetime.now(UTC) - timedelta(seconds=1))
        )
        await db.commit()

    late = await put(api, upload["id"], 2, part_of(data, 2))
    assert late.status_code == 410 and error_code(late) == "upload_expired"
    assert await run_stage(app, store, service.STAGE_CLEANUP) == 1
    row = await upload_row(app, upload["id"])
    assert row.state == "expired" and row.cleaned_at is not None
    assert store.open_multiparts() == 0
    assert (await api.get("/api/uploads")).json() == []


# --- Limits -----------------------------------------------------------------------------------


async def test_size_and_type_limits(app: FastAPI, api: httpx.AsyncClient) -> None:
    app.state.settings.upload_max_file_bytes = 10 * PART
    too_big = await api.post(
        "/api/uploads", json={"fileName": "big.mp4", "size": 10 * PART + 1, "mime": "video/mp4"}
    )
    assert too_big.status_code == 413 and error_code(too_big) == "file_too_large"
    for name, mime in (("notes.txt", "text/plain"), ("photo.jpg", "video/mp4"), ("x", "")):
        refused = await api.post("/api/uploads", json={"fileName": name, "size": 5, "mime": mime})
        assert refused.status_code == 415, (name, refused.text)
        assert error_code(refused) == "unsupported_media_type"
    bad_name = await api.post("/api/uploads", json={"fileName": "a/b.jpg", "size": 5})
    assert bad_name.status_code == 400 and error_code(bad_name) == "file_name_invalid"
    empty = await api.post("/api/uploads", json={"fileName": "a.jpg", "size": 0})
    assert empty.status_code == 422

    data = payload(PART + 1, seed=20)
    upload = await start(api, data)
    out_of_range = await put(api, upload["id"], 3, b"x")
    assert out_of_range.status_code == 400 and error_code(out_of_range) == "part_number_invalid"
    assert await count(app, Upload) == 1


async def test_open_sessions_per_user_are_limited(
    app: FastAPI, api: httpx.AsyncClient, actor: Actor
) -> None:
    app.state.settings.upload_max_sessions_per_user = 2
    for seed in (1, 2):
        await start(api, payload(10, seed=seed))
    third = await create(api, payload(10, seed=3))
    assert third.status_code == 429 and error_code(third) == "too_many_uploads"
    assert third.headers["Retry-After"]
    actor.be("bob")  # per user
    await start(api, payload(10, seed=3))


async def test_rate_limit(app: FastAPI, api: httpx.AsyncClient) -> None:
    app.state.settings.upload_rate_create_per_minute = 3
    for _ in range(3):
        assert (
            await api.post("/api/uploads/check", json={"sha256": ["0" * 64]})
        ).status_code == 200
    limited = await api.post("/api/uploads/check", json={"sha256": ["0" * 64]})
    assert limited.status_code == 429 and error_code(limited) == "rate_limited"
    assert int(limited.headers["Retry-After"]) >= 1


async def test_keys_must_be_ready(app: FastAPI, api: httpx.AsyncClient) -> None:
    app.state.keyring = Keyring({})
    response = await create(api, payload(10))
    assert response.status_code == 409 and error_code(response) == "setup_incomplete"


async def test_other_users_cannot_touch_a_session(
    app: FastAPI, api: httpx.AsyncClient, actor: Actor
) -> None:
    data = payload(PART, seed=21)
    upload = await start(api, data)
    actor.be("bob")
    for response in (
        await api.get(f"/api/uploads/{upload['id']}"),
        await put(api, upload["id"], 1, data),
        await complete(api, upload["id"]),
        await api.delete(f"/api/uploads/{upload['id']}"),
    ):
        assert response.status_code == 404 and error_code(response) == "upload_not_found"
    assert (await api.get("/api/uploads")).json() == []
    assert await count(app, UploadPart) == 0
    # Dedupe is per library: bob's library does not have alice's file.
    first = await upload_file(api, data)
    assert first.status_code == 200 and first.json()["duplicate"] is False
    actor.be("alice")
    assert (await api.get(f"/api/uploads/{upload['id']}")).json()["state"] == "uploading"


async def test_session_state_in_the_database(app: FastAPI, api: httpx.AsyncClient) -> None:
    """The DEK is stored only wrapped: the header holds it, and nothing else does."""
    upload = await start(api, payload(10))
    async with app.state.sessionmaker() as db:
        columns = (
            (await db.execute(text("SELECT * FROM uploads WHERE id = :id"), {"id": upload["id"]}))
            .one()
            ._mapping
        )
    row = await upload_row(app, upload["id"])
    header = Header.parse(row.crypto_header)
    assert header.role is Role.ORIGINAL and header.object_id == row.object_id
    assert header.kek_version == row.library_key_version
    blobs = [v for v in columns.values() if isinstance(v, bytes | memoryview)]
    assert [bytes(b) for b in blobs] == [row.crypto_header]
    assert row.object_key == f"o/{row.object_id.hex[-2:]}/{row.object_id}"


# --- Memory -----------------------------------------------------------------------------------


async def test_memory_stays_bounded_on_a_large_upload(app: FastAPI, api: httpx.AsyncClient) -> None:
    part = 1024 * 1024
    parts = 24
    app.state.settings.upload_part_size_bytes = part
    app.state.store = SinkStore()
    block = random.Random(1).randbytes(part)  # noqa: S311 - test data
    digest = hashlib.sha256()
    for _ in range(parts):
        digest.update(block)
    response = await api.post(
        "/api/uploads",
        json={"fileName": "big.mp4", "size": part * parts, "mime": "video/mp4",
              "sha256": digest.hexdigest()},
    )  # fmt: skip
    assert response.status_code == 201, response.text
    upload = response.json()["upload"]
    assert upload["partSize"] == part
    tracemalloc.start()
    try:
        tracemalloc.reset_peak()
        for n in range(1, parts + 1):
            sent = await put(api, upload["id"], n, block)
            assert sent.status_code == 200, sent.text
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    # A part is held as plaintext and ciphertext (about two parts), plus the client's copy;
    # nothing grows with the file (24 parts).
    assert peak < 6 * part, f"peak {peak} bytes for a {parts * part} byte upload"
    done = await complete(api, upload["id"])
    assert done.status_code == 200, done.text  # hashed from the running hash, no read-back
