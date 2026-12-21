"""Cloudflare R2: endpoint detection and the per-endpoint checksum default (no network), and
the wizard's bucket checks against a real R2 bucket when the storage-cloud workflow points
``OPENPHOTOS_TEST_S3_*`` at one."""

import os
from typing import Any

import pytest
from pydantic import SecretStr

from openphotos.config import Settings
from openphotos.db.models import StorageConfig
from openphotos.storage import S3Config, S3Store, create_store
from openphotos.storage.checks import run_checks
from openphotos.storage.checks.s3 import Reply, S3Inspector
from openphotos.storage.connection import Credentials, StorageSettings, build_store, connect
from openphotos.storage.s3 import is_r2_endpoint, resolve_checksum_mode
from openphotos.storage.saved import row_settings

ACCOUNT = "0123456789abcdef0123456789abcdef"
R2 = f"https://{ACCOUNT}.r2.cloudflarestorage.com"
R2_EU = f"https://{ACCOUNT}.eu.r2.cloudflarestorage.com"


@pytest.mark.parametrize(
    ("endpoint", "expected"),
    [
        (R2, True),
        (R2_EU, True),
        (f"https://{ACCOUNT}.fedramp.r2.cloudflarestorage.com", True),
        (f"https://{ACCOUNT.upper()}.R2.CloudflareStorage.com/", True),
        (f"https://{ACCOUNT}.r2.cloudflarestorage.com.", True),
        (None, False),
        ("", False),
        ("https://s3.eu-west-1.amazonaws.com", False),
        ("http://seaweedfs:8333", False),
        # Look-alikes: the suffix must end the host name, with a dot in front of it.
        (f"https://{ACCOUNT}.r2.cloudflarestorage.com.evil.example", False),
        ("https://evilr2.cloudflarestorage.com", False),
        ("https://r2.cloudflarestorage.com", False),
        (f"https://evil.example/{ACCOUNT}.r2.cloudflarestorage.com", False),
    ],
)
def test_r2_endpoints_are_recognised_by_host_name(endpoint: str | None, expected: bool) -> None:
    assert is_r2_endpoint(endpoint) is expected


@pytest.mark.parametrize(
    ("endpoint", "mode", "expected"),
    [
        (R2, None, "when_required"),
        (R2_EU, None, "when_required"),
        (R2, "when_supported", "when_supported"),  # an explicit choice always wins
        (R2, "when_required", "when_required"),
        (None, None, "when_supported"),
        ("http://seaweedfs:8333", None, "when_supported"),
        ("http://seaweedfs:8333", "when_required", "when_required"),
    ],
)
def test_checksum_mode_defaults_per_endpoint(
    endpoint: str | None, mode: Any, expected: str
) -> None:
    assert resolve_checksum_mode(endpoint, mode) == expected
    assert S3Config(bucket="b", endpoint_url=endpoint, checksum_mode=mode).checksum_mode == expected


@pytest.mark.anyio
async def test_the_resolved_mode_reaches_botocore() -> None:
    config = S3Config(
        bucket="b",
        endpoint_url=R2,
        region="auto",
        access_key_id=SecretStr("k"),
        secret_access_key=SecretStr("s"),
    )
    async with S3Store(config) as store:
        client = await store.raw_client()  # builds the client; makes no request
        assert client.meta.config.request_checksum_calculation == "when_required"
        assert client.meta.config.response_checksum_validation == "when_required"


def test_environment_settings_use_the_r2_default_unless_set(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("OPENPHOTOS_STORAGE_S3_CHECKSUM_MODE", raising=False)
    store = create_store(
        Settings(
            storage_provider="s3",
            storage_s3_bucket="b",
            storage_s3_endpoint_url=R2,
            storage_s3_region="auto",
        )
    )
    assert isinstance(store, S3Store)
    assert store.config.checksum_mode == "when_required"

    monkeypatch.setenv("OPENPHOTOS_STORAGE_S3_CHECKSUM_MODE", "when_supported")
    store = create_store(
        Settings(storage_provider="s3", storage_s3_bucket="b", storage_s3_endpoint_url=R2)
    )
    assert isinstance(store, S3Store)
    assert store.config.checksum_mode == "when_supported"


def test_wizard_settings_use_the_r2_default_unless_set() -> None:
    store = build_store(StorageSettings("s3", "b", endpoint=R2, region="auto"), None)
    assert isinstance(store, S3Store)
    assert store.config.checksum_mode == "when_required"
    store = build_store(
        StorageSettings("s3", "b", endpoint=R2, checksum_mode="when_supported"), None
    )
    assert isinstance(store, S3Store)
    assert store.config.checksum_mode == "when_supported"


@pytest.mark.parametrize(
    ("options", "expected"),
    [
        ({}, None),
        ({"checksum_mode": None}, None),
        ({"checksum_mode": "when_supported"}, "when_supported"),
        ({"checksum_mode": "when_required"}, "when_required"),
        ({"checksum_mode": "nonsense"}, None),
    ],
)
def test_saved_rows_keep_an_explicit_mode_only(options: dict[str, Any], expected: Any) -> None:
    row = StorageConfig(
        provider="s3",
        bucket="b",
        key_prefix="",
        endpoint=R2,
        path_style=True,
        options=options,
    )
    assert row_settings(row).checksum_mode == expected


@pytest.mark.anyio
async def test_the_egress_step_says_r2_has_no_egress_fees() -> None:
    async with S3Store(S3Config(bucket="b", endpoint_url=R2_EU, region="auto")) as store:
        inspector = S3Inspector(store, anonymous_probe=False)
        inspector._head = Reply("ok", {}, None)  # noqa: SLF001 - this step needs no request
        outcome = await inspector._egress()  # noqa: SLF001
    assert outcome.status == "info"
    assert "no egress fees" in outcome.message
    assert outcome.details["provider"] == "r2"


@pytest.mark.anyio
async def test_real_r2_bucket_passes_the_wizard_checks() -> None:
    """What "Test connection" in the wizard runs, with the R2 preset's settings."""
    endpoint = os.environ.get("OPENPHOTOS_TEST_S3_ENDPOINT")
    if not is_r2_endpoint(endpoint):
        pytest.skip("OPENPHOTOS_TEST_S3_ENDPOINT is not an R2 endpoint (storage-cloud workflow)")
    settings = StorageSettings(
        "s3",
        os.environ["OPENPHOTOS_TEST_S3_BUCKET"],
        region="auto",
        endpoint=endpoint,
        path_style=True,
    )
    credentials = Credentials(
        access_key_id=SecretStr(os.environ["OPENPHOTOS_TEST_S3_ACCESS_KEY"]),
        secret_access_key=SecretStr(os.environ["OPENPHOTOS_TEST_S3_SECRET_KEY"]),
    )
    connection = connect(settings, credentials)
    try:
        report = await run_checks(
            connection.store, connection.inspector, provider="s3", bucket=settings.bucket
        )
    finally:
        await connection.aclose()
    summary = [(r.id, r.status, r.message) for r in report.results]
    print("\n".join(f"{step}: {status}: {message}" for step, status, message in summary))
    assert report.can_save, summary
    public = report.step("public_access")
    assert public is not None
    assert public.status != "fail", summary
