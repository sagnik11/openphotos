"""S3Store against moto (always, locally) and a real S3-compatible server (SeaweedFS in CI, AWS).

External backend selection (all optional locally; the tests skip when the bucket is unset):

* ``OPENPHOTOS_TEST_S3_BUCKET``: bucket to use (must exist)
* ``OPENPHOTOS_TEST_S3_ENDPOINT``: endpoint URL; leave unset for AWS
* ``OPENPHOTOS_TEST_S3_ACCESS_KEY`` / ``OPENPHOTOS_TEST_S3_SECRET_KEY``; unset uses the AWS chain
* ``OPENPHOTOS_TEST_S3_REGION`` (default us-east-1), ``OPENPHOTOS_TEST_S3_PATH_STYLE`` (1 or 0)
* ``OPENPHOTOS_TEST_S3_CHECKSUM_MODE`` (when_supported or when_required; unset picks per endpoint)
* ``OPENPHOTOS_TEST_S3_FLAVOR``: ``seaweedfs`` enables the SeaweedFS-only xfails below
* ``OPENPHOTOS_REQUIRE_S3``: fail instead of skip when the bucket is unset (CI sets it)
"""

import os
import socket
import time
from collections.abc import AsyncIterator, Iterator
from typing import Literal, cast

import boto3
import pytest
from botocore.config import Config as BotoConfig
from conformance import ObjectStoreConformance
from pydantic import SecretStr

from openphotos.storage import ObjectStore, RetryPolicy, S3Config, S3Store

FAST = RetryPolicy(attempts=2, base_delay_s=0.0, max_delay_s=0.0, jitter=0.0)

MOTO_BUCKET = "openphotos-test"
MOTO_KEY = "test-access-key"
MOTO_SECRET = "test-secret-key-for-moto-only"  # noqa: S105


@pytest.fixture(scope="session")
def moto_endpoint() -> Iterator[str]:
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
        endpoint = f"http://127.0.0.1:{port}"
        boto3.client(
            "s3",
            endpoint_url=endpoint,
            region_name="us-east-1",
            aws_access_key_id=MOTO_KEY,
            aws_secret_access_key=MOTO_SECRET,
            config=BotoConfig(s3={"addressing_style": "path"}),
        ).create_bucket(Bucket=MOTO_BUCKET)
        yield endpoint
    finally:
        server.stop()


def moto_config(endpoint: str, **overrides: bool | str) -> S3Config:
    return S3Config(
        **{
            "bucket": MOTO_BUCKET,
            "endpoint_url": endpoint,
            "region": "us-east-1",
            "access_key_id": SecretStr(MOTO_KEY),
            "secret_access_key": SecretStr(MOTO_SECRET),
            "path_style": True,
            **overrides,
        }  # type: ignore[arg-type]
    )


def external_config() -> S3Config:
    bucket = os.environ.get("OPENPHOTOS_TEST_S3_BUCKET")
    if not bucket:
        if os.environ.get("OPENPHOTOS_REQUIRE_S3"):
            pytest.fail("OPENPHOTOS_REQUIRE_S3 is set but OPENPHOTOS_TEST_S3_BUCKET is not")
        pytest.skip(
            "no S3 backend configured: set OPENPHOTOS_TEST_S3_BUCKET (and, for SeaweedFS, "
            "OPENPHOTOS_TEST_S3_ENDPOINT, _ACCESS_KEY, _SECRET_KEY, _PATH_STYLE=1)"
        )
    access = os.environ.get("OPENPHOTOS_TEST_S3_ACCESS_KEY")
    secret = os.environ.get("OPENPHOTOS_TEST_S3_SECRET_KEY")
    # Unset: picked per endpoint, as in production (when_required for R2, else the SDK default).
    mode = os.environ.get("OPENPHOTOS_TEST_S3_CHECKSUM_MODE") or None
    assert mode in (None, "when_supported", "when_required")
    return S3Config(
        bucket=bucket,
        endpoint_url=os.environ.get("OPENPHOTOS_TEST_S3_ENDPOINT") or None,
        region=os.environ.get("OPENPHOTOS_TEST_S3_REGION", "us-east-1"),
        access_key_id=SecretStr(access) if access else None,
        secret_access_key=SecretStr(secret) if secret else None,
        path_style=os.environ.get("OPENPHOTOS_TEST_S3_PATH_STYLE") == "1",
        checksum_mode=cast(Literal["when_supported", "when_required"] | None, mode),
    )


class TestS3StoreOnMoto(ObjectStoreConformance):
    """Conformance on moto in server mode. Needs no Docker, so it runs everywhere.

    The xfails below are moto emulation gaps, not S3Store bugs; SeaweedFS in CI runs the same cases
    without them (see TestS3StoreOnRealServer).
    """

    @pytest.fixture
    async def store(self, moto_endpoint: str) -> AsyncIterator[S3Store]:
        async with S3Store(
            moto_config(
                moto_endpoint,
            ),
            retry_policy=FAST,
        ) as store:
            yield store

    # Moto gaps (moto 5.x). Strict, so they turn into failures once moto is fixed.

    @pytest.mark.xfail(
        strict=True, reason="moto answers 500 (KeyError) when completing an aborted upload"
    )
    async def test_multipart_abort(self, store: ObjectStore, prefix: str) -> None:
        await super().test_multipart_abort(store, prefix)

    @pytest.mark.xfail(
        strict=True, reason="moto answers 500 (KeyError) for unknown upload ids on complete"
    )
    async def test_multipart_unknown_upload(self, store: ObjectStore, prefix: str) -> None:
        await super().test_multipart_unknown_upload(store, prefix)

    @pytest.mark.xfail(strict=True, reason="moto does not bind an upload id to its key")
    async def test_multipart_upload_id_is_bound_to_its_key(
        self, store: ObjectStore, prefix: str
    ) -> None:
        await super().test_multipart_upload_id_is_bound_to_its_key(store, prefix)

    @pytest.mark.xfail(strict=True, reason="moto keeps a completed upload and completes it again")
    async def test_multipart_complete_twice(self, store: ObjectStore, prefix: str) -> None:
        await super().test_multipart_complete_twice(store, prefix)


# Genuine SeaweedFS deviations from S3 (strict xfails, applied only when
# OPENPHOTOS_TEST_S3_FLAVOR=seaweedfs, so a real AWS run is never excused). Checked on 4.58.
SEAWEEDFS_XFAILS = {
    "test_multipart_reuploading_a_part_replaces_it": (
        "SeaweedFS does not validate part ETags at complete, so a stale ETag is accepted"
    ),
    "test_multipart_unknown_upload": (
        "SeaweedFS answers 400 InvalidRequest instead of NoSuchUpload for a malformed upload id"
    ),
    "test_multipart_complete_twice": (
        "SeaweedFS lets a completed upload be completed again instead of NoSuchUpload"
    ),
}


class TestS3StoreOnRealServer(ObjectStoreConformance):
    """Conformance on SeaweedFS (CI), or AWS S3 and Cloudflare R2 (storage-cloud workflow). Skips
    when unconfigured."""

    @pytest.fixture(autouse=True)
    def _flavor_xfails(self, request: pytest.FixtureRequest) -> None:
        if os.environ.get("OPENPHOTOS_TEST_S3_FLAVOR") == "seaweedfs":
            reason = SEAWEEDFS_XFAILS.get(request.node.originalname)
            if reason:
                request.applymarker(pytest.mark.xfail(strict=True, reason=reason))

    @pytest.fixture
    async def store(self) -> AsyncIterator[S3Store]:
        async with S3Store(external_config()) as store:
            yield store
