"""``PUT /api/uploads/file``: a small file as a whole, and what it costs next to a session."""

import asyncio
import base64
import json
import uuid
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from pipelinekit import DistantDatabase
from sqlalchemy import func, select
from uploadkit import PART, Actor, TestStore, error_code, payload, sha, upload_file

from openphotos.api.main import create_app
from openphotos.auth.csrf import CSRF_HEADER
from openphotos.auth.deps import current_principal
from openphotos.config import Settings
from openphotos.crypto.keks import KekKind
from openphotos.crypto.ophe import Expect, Role
from openphotos.crypto.store import EncryptedStore
from openphotos.db.models import Asset, Job, StoredObject, Upload
from openphotos.keys.sql import SqlKeyRepository
from openphotos.storage import StorageUnavailable
from openphotos.uploads import service

pytestmark = pytest.mark.anyio


async def send(api: httpx.AsyncClient, data: bytes, **info: Any) -> httpx.Response:
    told: dict[str, Any] = {
        "fileName": "IMG_0001.jpg",
        "size": len(data),
        "mime": "image/jpeg",
        "sha256": sha(data),
        **info,
    }
    return await api.put(
        "/api/uploads/file",
        content=data,
        headers={"X-OpenPhotos-File": base64.b64encode(json.dumps(told).encode()).decode()},
    )


async def count(app: FastAPI, model: Any) -> int:
    async with app.state.sessionmaker() as db:
        return await db.scalar(select(func.count()).select_from(model)) or 0


async def test_a_file_becomes_an_asset_that_reads_back(
    app: FastAPI, api: httpx.AsyncClient, store: TestStore, actor: Actor
) -> None:
    data = payload(PART - 7)
    response = await send(
        api, data, fileName="Été 1.jpg", lastModified=1_700_000_000_000, hints={"tzOffsetMin": 60}
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["state"] == "complete" and body["duplicate"] is False

    async with app.state.sessionmaker() as db:
        asset = await db.get(Asset, uuid.UUID(body["assetId"]))
        assert asset is not None
        assert (asset.file_name, asset.sha256, asset.bytes) == ("Été 1.jpg", sha(data), len(data))
        assert (asset.library_id, asset.uploaded_by) == (actor.library("alice"), actor.user_id)
        row = (
            await db.execute(select(StoredObject).where(StoredObject.asset_id == asset.id))
        ).scalar_one()
        jobs = {j.stage: j.payload for j in await db.scalars(select(Job))}
        assert set(jobs) == {"metadata", "thumb"}
        assert jobs["metadata"]["hints"] == {"tzOffsetMin": 60}
        assert jobs["metadata"]["client_modified_at"].startswith("2023-11-14T22:13:20")
        kek = await app.state.keyring.library_kek(SqlKeyRepository(db), row.library_id)
    assert row.bytes == len(store.get_bytes(row.key))
    source = await EncryptedStore(store).get(
        row.key,
        kek=kek,
        expect=Expect(
            Role.ORIGINAL, row.library_id, row.id, row.library_key_version, KekKind.LIBRARY
        ),
        header=row.crypto_header,
        plaintext_bytes=row.plaintext_bytes,
    )
    assert b"".join([piece async for piece in source]) == data
    assert await count(app, Upload) == 0
    assert all(data[:200] not in held for held in store.everything())


async def test_sending_it_again_finds_it(
    app: FastAPI, api: httpx.AsyncClient, store: TestStore
) -> None:
    data = payload(5000)
    first = (await send(api, data)).json()
    held = len(store.everything())
    again = await send(api, data, fileName="copy.jpg")
    assert again.json() == {
        "state": "complete",
        "assetId": first["assetId"],
        "duplicate": True,
        "restored": False,
    }
    assert len(store.everything()) == held

    # The same file twice at the same moment: one asset, and one object.
    other = payload(6000, seed=2)
    both = [r.json() for r in await asyncio.gather(send(api, other), send(api, other))]
    assert both[0]["assetId"] == both[1]["assetId"]
    assert sorted(r["duplicate"] for r in both) == [False, True]
    assert len(store.everything()) == held + 1


async def test_a_file_from_the_trash_comes_back_and_one_being_purged_has_to_wait(
    app: FastAPI, api: httpx.AsyncClient, store: TestStore
) -> None:
    data = payload(5000)
    asset_id = (await send(api, data)).json()["assetId"]
    held = len(store.everything())
    await api.post("/api/assets/trash", json={"assetIds": [asset_id]})
    again = (await send(api, data)).json()
    assert again["assetId"] == asset_id and again["duplicate"] is True
    async with app.state.sessionmaker() as db:
        asset = await db.get(Asset, uuid.UUID(asset_id))
        assert asset is not None and asset.trashed_at is None

    await api.post("/api/assets/trash", json={"assetIds": [asset_id]})
    await api.post("/api/trash/purge", json={"assetIds": [asset_id]})
    refused = await send(api, data)
    assert refused.status_code == 503 and error_code(refused) == "asset_being_deleted"
    assert int(refused.headers["Retry-After"]) > 0
    assert len(store.everything()) == held


async def test_what_it_refuses(app: FastAPI, api: httpx.AsyncClient, store: TestStore) -> None:
    data = payload(5000)
    large = payload(PART + 1)
    # The first file also puts the copies of the keys in the bucket. (After a copy that failed, the
    # server refuses files for five seconds.)
    first = await send(api, payload(10, seed=9))
    assert first.status_code == 200, first.text
    held = len(store.everything())
    cases = [
        (await send(api, large), 413, "too_large_for_one_request"),
        (await send(api, data, sha256=sha(b"other")), 409, "hash_mismatch"),
        (await send(api, data, size=4999), 400, "part_size_invalid"),
        (await send(api, data, fileName="notes.txt", mime="text/plain"), 415, None),
        (await send(api, data, sha256=None), 400, "hash_required"),
        (await api.put("/api/uploads/file", content=data), 400, "file_info_invalid"),
        (
            await api.put(
                "/api/uploads/file", content=data, headers={"X-OpenPhotos-File": "no base64"}
            ),
            400,
            "file_info_invalid",
        ),
    ]
    for response, status, code in cases:
        assert response.status_code == status, response.text
        assert code is None or error_code(response) == code
    assert cases[0][0].json()["detail"]["maxBytes"] == PART
    assert await count(app, Asset) == 1
    assert len(store.everything()) == held


async def test_a_failure_leaves_nothing_behind(
    app: FastAPI, api: httpx.AsyncClient, store: TestStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    data = payload(5000)
    # The first file also puts the copies of the keys in the bucket. (After a copy that failed, the
    # server refuses files for five seconds.)
    first = await send(api, payload(10, seed=9))
    assert first.status_code == 200, first.text
    held = len(store.everything())
    real_put, real_finalize = store.put, service.finalize

    async def no_bucket(*_args: Any, **_kwargs: Any) -> None:
        raise StorageUnavailable("injected failure")

    monkeypatch.setattr(store, "put", no_bucket)
    refused = await send(api, data)
    assert refused.status_code == 503 and error_code(refused) == "storage_unavailable"
    monkeypatch.setattr(store, "put", real_put)

    assert len(store.everything()) == held
    stored: list[int] = []

    async def no_commit(*args: Any, **kwargs: Any) -> None:
        stored.append(len(store.everything()))
        await real_finalize(*args, **kwargs)  # every row is written, and then lost
        raise RuntimeError("injected failure")

    monkeypatch.setattr(service, "finalize", no_commit)
    with pytest.raises(RuntimeError, match="injected"):
        await send(api, data)
    assert stored == [held + 1]  # the file was in the bucket when the database failed
    assert len(store.everything()) == held
    assert (await count(app, Asset), await count(app, StoredObject)) == (1, 1)
    monkeypatch.setattr(service, "finalize", real_finalize)
    assert (await send(api, data)).json()["duplicate"] is False


async def test_it_takes_few_round_trips_to_the_database(
    app: FastAPI,
    actor: Actor,
    settings: Settings,
    store: TestStore,
    migrated_url: str,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The database can be 230 ms away (``tests/media/test_pipeline_cost.py``), so the number of
    round trips decides how fast small files go. Finding out who asks costs one more here, because
    the sign-in is stubbed."""
    files = 5
    async with DistantDatabase(migrated_url, 0.0) as far:
        distant = create_app(settings.model_copy(update={"database_url": far.url}))
        distant.state.keyring, distant.state.store = app.state.keyring, store
        distant.dependency_overrides[current_principal] = app.dependency_overrides[
            current_principal
        ]
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=distant, client=("203.0.113.10", 50000)),
            base_url="https://testserver",
            headers={CSRF_HEADER: "1"},
            timeout=60,
        ) as api:

            async def trips(seed: int, whole: bool) -> float:
                for warm in (True, False):  # opening a connection costs some, and is not counted
                    far.round_trips = 0
                    far.statements.clear()
                    for n in range(files):
                        data = payload(5000, seed=seed + n + 100 * warm)
                        answer = await (send(api, data) if whole else upload_file(api, data))
                        assert answer.json()["duplicate"] is False, answer.text
                return far.round_trips / files

            session = await trips(1000, whole=False)
            whole = await trips(2000, whole=True)
            detail = "\n".join(f"{n:4d}  {text}" for text, n in far.statements.most_common(30))
        await distant.state.engine.dispose()
    with capsys.disabled():
        print(f"\nround trips per small file: {whole:.1f} whole, {session:.1f} with a session")
    assert whole <= 14, f"{whole:.1f} round trips per file:\n{detail}"
    assert whole * 2 < session
