"""GCSStore conformance: the in-process MiniGCS (always), fake-gcs-server (CI) or a real bucket.

External backend selection (all optional locally; the tests skip when the bucket is unset):

* ``OPENPHOTOS_TEST_GCS_BUCKET``: bucket to use (must exist)
* ``OPENPHOTOS_TEST_GCS_ENDPOINT``: emulator URL such as ``http://127.0.0.1:4443``; unset for GCS
* ``OPENPHOTOS_TEST_GCS_CREDENTIALS_FILE``: service-account key file; unset uses ADC
* ``OPENPHOTOS_TEST_GCS_FLAVOR``: ``fakegcs`` enables the fake-gcs-server-only xfails below
* ``OPENPHOTOS_REQUIRE_GCS``: fail instead of skip when the bucket is unset (CI sets it)
"""

import os
from collections.abc import AsyncIterator, Iterator
from pathlib import Path

import pytest
from conformance import ObjectStoreConformance
from mini_gcs import BUCKET, MiniGCS

from openphotos.storage import GCSConfig, GCSStore, RetryPolicy

FAST = RetryPolicy(attempts=2, base_delay_s=0.0, max_delay_s=0.0, jitter=0.0)


@pytest.fixture(scope="session")
def mini_gcs() -> Iterator[MiniGCS]:
    with MiniGCS() as gcs:
        yield gcs


def external_config() -> GCSConfig:
    bucket = os.environ.get("OPENPHOTOS_TEST_GCS_BUCKET")
    if not bucket:
        if os.environ.get("OPENPHOTOS_REQUIRE_GCS"):
            pytest.fail("OPENPHOTOS_REQUIRE_GCS is set but OPENPHOTOS_TEST_GCS_BUCKET is not")
        pytest.skip(
            "no GCS backend configured: set OPENPHOTOS_TEST_GCS_BUCKET (and, for an emulator, "
            "OPENPHOTOS_TEST_GCS_ENDPOINT=http://127.0.0.1:4443)"
        )
    creds = os.environ.get("OPENPHOTOS_TEST_GCS_CREDENTIALS_FILE")
    return GCSConfig(
        bucket=bucket,
        endpoint_url=os.environ.get("OPENPHOTOS_TEST_GCS_ENDPOINT") or None,
        credentials_file=Path(creds) if creds else None,
    )


class TestGCSStoreOnMiniGCS(ObjectStoreConformance):
    """Conformance against the in-process fake. Needs no Docker, so it runs everywhere."""

    @pytest.fixture
    async def store(self, mini_gcs: MiniGCS) -> AsyncIterator[GCSStore]:
        async with GCSStore(
            GCSConfig(bucket=BUCKET, endpoint_url=mini_gcs.url), retry_policy=FAST
        ) as store:
            yield store


# Genuine fake-gcs-server deviations from GCS (strict xfails, applied only when
# OPENPHOTOS_TEST_GCS_FLAVOR=fakegcs, so a real GCS run is never excused).
FAKEGCS_XFAILS: dict[str, str] = {}


class TestGCSStoreOnRealServer(ObjectStoreConformance):
    """Conformance on fake-gcs-server (CI) or a real GCS bucket (storage-cloud workflow)."""

    @pytest.fixture(autouse=True)
    def _flavor_xfails(self, request: pytest.FixtureRequest) -> None:
        if os.environ.get("OPENPHOTOS_TEST_GCS_FLAVOR") == "fakegcs":
            reason = FAKEGCS_XFAILS.get(request.node.originalname)
            if reason:
                request.applymarker(pytest.mark.xfail(strict=True, reason=reason))

    @pytest.fixture
    async def store(self) -> AsyncIterator[GCSStore]:
        async with GCSStore(external_config()) as store:
            yield store
