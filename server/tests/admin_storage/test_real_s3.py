"""The wizard end to end with the real adapters: S3Store and the S3 inspector against moto."""

import socket
import time
import uuid
from collections.abc import Iterator
from typing import Any

import boto3
import httpx
import pytest
from botocore.config import Config as BotoConfig
from fastapi import FastAPI

from openphotos.storage import S3Store

pytestmark = pytest.mark.anyio

KEY = "wizard-access-key"
SECRET = "wizard-secret-key-for-moto-only"


@pytest.fixture(scope="session")
def moto_url() -> Iterator[str]:
    from moto.server import ThreadedMotoServer

    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    server = ThreadedMotoServer(ip_address="127.0.0.1", port=port, verbose=False)
    server.start()
    try:
        deadline = time.monotonic() + 15
        while True:
            try:
                socket.create_connection(("127.0.0.1", port), timeout=0.5).close()
                break
            except OSError:
                if time.monotonic() > deadline:
                    raise
                time.sleep(0.1)
        yield f"http://127.0.0.1:{port}"
    finally:
        server.stop()


@pytest.fixture
def bucket(moto_url: str) -> Any:
    client = boto3.client(
        "s3",
        endpoint_url=moto_url,
        region_name="us-east-1",
        aws_access_key_id=KEY,
        aws_secret_access_key=SECRET,
        config=BotoConfig(s3={"addressing_style": "path"}),
    )
    client.bucket_name = f"wiz-{uuid.uuid4().hex[:12]}"  # pyright: ignore[reportAttributeAccessIssue]
    client.create_bucket(Bucket=client.bucket_name)
    return client


@pytest.fixture
def real_connect(app: FastAPI) -> None:
    """Use the real ``connect``: drop the fake backend the shared fixture installed."""
    del app.state.connect


def body(moto_url: str, bucket: Any) -> dict[str, Any]:
    return {
        "provider": "s3",
        "bucket": bucket.bucket_name,
        "endpoint": moto_url,
        "region": "us-east-1",
        "pathStyle": True,
        "credentials": {"accessKeyId": KEY, "secretAccessKey": SECRET},
    }


async def test_save_then_use_the_bucket_with_the_unsealed_credentials(
    api: httpx.AsyncClient, app: FastAPI, real_connect: None, moto_url: str, bucket: Any
) -> None:
    response = await api.put("/api/admin/storage", json=body(moto_url, bucket))
    assert response.status_code == 200, response.text
    steps = {r["id"]: r["status"] for r in response.json()["report"]["results"]}
    assert steps["connectivity"] == steps["delete"] == steps["multipart"] == "ok"
    assert steps["public_access"] == "ok"
    assert steps["abort_multipart"] == "warn"

    store = await app.state.storage.get()
    assert isinstance(store, S3Store)
    await store.put("o/ab/hello", b"hello")
    assert b"".join([c async for c in await store.get("o/ab/hello")]) == b"hello"
    keys = [o["Key"] for o in bucket.list_objects_v2(Bucket=bucket.bucket_name).get("Contents", [])]
    copies = [k for k in keys if k.startswith("keys/")]
    # Nothing but the instance marker and key copies: the probe objects are gone.
    assert [k for k in keys if k not in copies] == ["meta/instance.json", "o/ab/hello"]


async def test_a_public_bucket_is_refused(
    api: httpx.AsyncClient, app: FastAPI, real_connect: None, moto_url: str, bucket: Any
) -> None:
    bucket.put_bucket_acl(Bucket=bucket.bucket_name, ACL="public-read")
    response = await api.put("/api/admin/storage", json=body(moto_url, bucket))
    assert response.status_code == 422
    report = response.json()["detail"]["report"]
    public = next(r for r in report["results"] if r["id"] == "public_access")
    assert public["status"] == "fail"
    assert (await api.get("/api/admin/storage")).json()["configured"] is False
    leftovers = bucket.list_objects_v2(Bucket=bucket.bucket_name).get("Contents", [])
    assert leftovers == []


async def test_wrong_credentials_are_a_clear_connectivity_failure(
    api: httpx.AsyncClient, real_connect: None, moto_url: str, bucket: Any
) -> None:
    bad = body(moto_url, bucket)
    bad["bucket"] = "no-such-bucket-here"
    response = await api.post("/api/admin/storage/test", json=bad)
    assert response.status_code == 200
    report = response.json()
    connectivity = report["results"][0]
    assert connectivity["id"] == "connectivity"
    assert connectivity["status"] == "fail"
    assert report["canSave"] is False
    assert SECRET not in response.text
