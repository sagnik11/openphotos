"""S3Store unit tests that need no server: error mapping, redaction, settings, fault injection."""

import logging
from typing import Any

import aiohttp
import pytest
from botocore.exceptions import (
    ClientError,
    ConnectTimeoutError,
    EndpointConnectionError,
    NoCredentialsError,
    ReadTimeoutError,
)
from pydantic import SecretStr

from openphotos.config import Settings
from openphotos.storage import (
    InvalidPart,
    InvalidRange,
    NotFound,
    PermissionDenied,
    PreconditionFailed,
    RetryPolicy,
    S3Config,
    S3Store,
    StorageConfigError,
    StorageError,
    StorageUnavailable,
    Throttled,
    create_store,
)
from openphotos.storage.s3 import map_s3_error

SECRET = "super-secret-value-123"  # noqa: S105
KEY_ID = "AKIAEXAMPLEKEYID0000"
FAST = RetryPolicy(attempts=4, base_delay_s=0.0, max_delay_s=0.0, jitter=0.0)


def client_error(code: str, status: int, message: str = "provider text") -> ClientError:
    return ClientError(
        {
            "Error": {"Code": code, "Message": message},
            "ResponseMetadata": {"HTTPStatusCode": status},
        },
        "Op",
    )


@pytest.mark.parametrize(
    ("code", "status", "expected"),
    [
        ("NoSuchKey", 404, NotFound),
        ("NoSuchUpload", 404, NotFound),
        ("404", 404, NotFound),
        ("PreconditionFailed", 412, PreconditionFailed),
        ("ConditionalRequestConflict", 409, PreconditionFailed),
        ("AccessDenied", 403, PermissionDenied),
        ("InvalidAccessKeyId", 403, PermissionDenied),
        ("SignatureDoesNotMatch", 403, PermissionDenied),
        ("ExpiredToken", 400, PermissionDenied),
        ("InvalidRange", 416, InvalidRange),
        ("", 416, InvalidRange),
        ("InvalidPart", 400, InvalidPart),
        ("InvalidPartOrder", 400, InvalidPart),
        ("EntityTooSmall", 400, InvalidPart),
        ("SlowDown", 503, Throttled),
        ("Throttling", 400, Throttled),
        ("", 429, Throttled),
        ("InternalError", 500, StorageUnavailable),
        ("ServiceUnavailable", 503, StorageUnavailable),
        ("", 502, StorageUnavailable),
        ("RequestTimeout", 400, StorageUnavailable),
        ("NoSuchBucket", 404, StorageError),
        ("MalformedXML", 400, StorageError),
    ],
)
def test_client_errors_map_to_typed_errors(
    code: str, status: int, expected: type[Exception]
) -> None:
    mapped = map_s3_error(client_error(code, status), "op")
    assert type(mapped) is expected or (
        expected is StorageUnavailable and isinstance(mapped, StorageUnavailable)
    )


def test_missing_bucket_is_not_reported_as_a_missing_object() -> None:
    assert not isinstance(map_s3_error(client_error("NoSuchBucket", 404), "head"), NotFound)


def test_retryability() -> None:
    assert map_s3_error(client_error("SlowDown", 503), "op").retryable
    assert map_s3_error(client_error("InternalError", 500), "op").retryable
    assert not map_s3_error(client_error("AccessDenied", 403), "op").retryable
    assert not map_s3_error(client_error("NoSuchKey", 404), "op").retryable


@pytest.mark.parametrize(
    "exc",
    [
        ConnectTimeoutError(endpoint_url="http://x"),
        ReadTimeoutError(endpoint_url="http://x"),
        EndpointConnectionError(endpoint_url="http://x"),
        aiohttp.ClientConnectionError("reset"),
        TimeoutError(),
        ConnectionResetError(),
    ],
)
def test_network_failures_are_unavailable(exc: Exception) -> None:
    mapped = map_s3_error(exc, "get")
    assert isinstance(mapped, StorageUnavailable)
    assert mapped.retryable


def test_missing_credentials_are_permission_denied() -> None:
    assert isinstance(map_s3_error(NoCredentialsError(), "put"), PermissionDenied)


def test_error_text_never_includes_provider_message_or_url() -> None:
    err = client_error(
        "AccessDenied", 403, f"key {KEY_ID} secret {SECRET} http://h/?X-Amz-Signature=ab"
    )
    text = str(map_s3_error(err, "put"))
    assert text == "S3 put failed (HTTP 403, AccessDenied)"
    net = str(map_s3_error(EndpointConnectionError(endpoint_url="http://user:pw@h/"), "get"))
    assert "user" not in net
    assert "pw" not in net


# -- configuration and redaction ---------------------------------------------------------------


def config(**kw: Any) -> S3Config:
    base: dict[str, Any] = {
        "bucket": "b",
        "access_key_id": SecretStr(KEY_ID),
        "secret_access_key": SecretStr(SECRET),
    }
    return S3Config(**{**base, **kw})


def test_reprs_do_not_leak_credentials() -> None:
    cfg = config(endpoint_url="http://seaweedfs:8333")
    for text in (repr(cfg), str(cfg), repr(S3Store(cfg)), str(S3Store(cfg))):
        assert SECRET not in text
        assert KEY_ID not in text


def test_settings_repr_does_not_leak_credentials() -> None:
    settings = Settings(
        storage_provider="s3",
        storage_s3_bucket="b",
        storage_s3_access_key_id=SecretStr(KEY_ID),
        storage_s3_secret_access_key=SecretStr(SECRET),
    )
    text = repr(settings) + str(settings) + repr(settings.model_dump())
    assert SECRET not in text
    assert KEY_ID not in text
    assert settings.storage_s3_secret_access_key is not None
    assert settings.storage_s3_secret_access_key.get_secret_value() == SECRET


def test_settings_read_credentials_from_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENPHOTOS_STORAGE_S3_SECRET_ACCESS_KEY", SECRET)
    settings = Settings()
    assert isinstance(settings.storage_s3_secret_access_key, SecretStr)
    assert SECRET not in repr(settings)


def test_config_validation_messages_do_not_leak() -> None:
    with pytest.raises(ValueError, match="both") as info:
        S3Config(bucket="b", access_key_id=SecretStr(KEY_ID))
    assert KEY_ID not in str(info.value)
    with pytest.raises(ValueError, match="credentials"):
        S3Config(bucket="b", endpoint_url=f"http://user:{SECRET}@host:9000")
    with pytest.raises(ValueError, match="http"):
        S3Config(bucket="b", endpoint_url="ftp://host")
    with pytest.raises(ValueError, match="bucket"):
        S3Config(bucket="")
    with pytest.raises(ValueError, match="part_size"):
        S3Config(bucket="b", part_size=1024)


def test_prefix_is_normalised_and_validated() -> None:
    assert config(prefix="/a/b/").prefix == "a/b/"
    assert config(prefix="").prefix == ""
    with pytest.raises(Exception, match="segment"):
        config(prefix="a//b")


def test_factory_builds_s3_store_and_checks_settings() -> None:
    store = create_store(Settings(storage_provider="s3", storage_s3_bucket="bkt"))
    assert isinstance(store, S3Store)
    with pytest.raises(StorageConfigError, match="BUCKET"):
        create_store(Settings(storage_provider="s3"))
    with pytest.raises(StorageConfigError) as info:
        create_store(
            Settings(
                storage_provider="s3",
                storage_s3_bucket="b",
                storage_s3_endpoint_url=f"http://u:{SECRET}@h",
            )
        )
    assert SECRET not in str(info.value)


def test_s3_is_allowed_in_production() -> None:
    store = create_store(
        Settings(environment="production", storage_provider="s3", storage_s3_bucket="bkt")
    )
    assert isinstance(store, S3Store)


# -- fault injection ---------------------------------------------------------------------------


class FlakyClient:
    """Fails the first ``failures`` calls of each method, then succeeds."""

    def __init__(self, failures: list[Exception]) -> None:
        self.failures = list(failures)
        self.calls: list[str] = []

    def _maybe_fail(self, name: str) -> None:
        self.calls.append(name)
        if self.failures:
            raise self.failures.pop(0)

    async def head_object(self, **_: Any) -> dict[str, Any]:
        self._maybe_fail("head_object")
        from datetime import UTC, datetime

        return {
            "ContentLength": 3,
            "ETag": '"abc"',
            "LastModified": datetime(2026, 1, 1, tzinfo=UTC),
            "ContentType": "text/plain",
        }

    async def upload_part(self, **kw: Any) -> dict[str, Any]:
        self._maybe_fail("upload_part")
        return {"ETag": '"p1"'}

    async def delete_objects(self, **kw: Any) -> dict[str, Any]:
        self._maybe_fail("delete_objects")
        return {}

    async def list_objects_v2(self, **kw: Any) -> dict[str, Any]:
        self._maybe_fail("list_objects_v2")
        return {"Contents": [], "IsTruncated": False}


def flaky_store(client: FlakyClient) -> S3Store:
    store = S3Store(config(), retry_policy=FAST)

    async def fake_client() -> FlakyClient:
        return client

    store._client = fake_client  # type: ignore[method-assign]  # noqa: SLF001
    return store


@pytest.mark.anyio
async def test_transient_failures_are_retried_then_succeed() -> None:
    client = FlakyClient([client_error("SlowDown", 503), client_error("InternalError", 500)])
    info = await flaky_store(client).head("a/b")
    assert info is not None
    assert info.content_type == "text/plain"
    assert client.calls == ["head_object"] * 3


@pytest.mark.anyio
async def test_retries_run_out_and_surface_a_typed_error() -> None:
    client = FlakyClient([client_error("SlowDown", 503)] * 10)
    with pytest.raises(Throttled):
        await flaky_store(client).list_page("a/")
    assert client.calls == ["list_objects_v2"] * FAST.attempts


@pytest.mark.anyio
async def test_permanent_failures_are_not_retried() -> None:
    client = FlakyClient([client_error("AccessDenied", 403)] * 3)
    with pytest.raises(PermissionDenied):
        await flaky_store(client).head("a/b")
    assert client.calls == ["head_object"]


@pytest.mark.anyio
async def test_each_part_is_retried_on_its_own() -> None:
    client = FlakyClient([ReadTimeoutError(endpoint_url="http://x")])
    ref = await flaky_store(client).upload_part("a/b", "upload-id", 1, b"data")
    assert (ref.part_number, ref.etag) == (1, "p1")
    assert client.calls == ["upload_part", "upload_part"]


@pytest.mark.anyio
async def test_per_key_delete_errors_are_mapped_and_retried() -> None:
    class PartialFailure(FlakyClient):
        async def delete_objects(self, **kw: Any) -> dict[str, Any]:
            self.calls.append("delete_objects")
            if len(self.calls) == 1:
                return {"Errors": [{"Key": "a", "Code": "InternalError"}]}
            return {}

    client = PartialFailure([])
    await flaky_store(client).delete(["a/b"])
    assert client.calls == ["delete_objects"] * 2


@pytest.mark.anyio
async def test_invalid_keys_are_rejected_before_any_request() -> None:
    client = FlakyClient([])
    store = flaky_store(client)
    with pytest.raises(StorageError):
        await store.delete(["ok/key", "../bad"])
    assert client.calls == []


@pytest.mark.anyio
async def test_failed_requests_do_not_log_credentials(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    client = FlakyClient([client_error("AccessDenied", 403, f"{KEY_ID} {SECRET}")])
    with pytest.raises(PermissionDenied) as info:
        await flaky_store(client).head("a/b")
    assert SECRET not in str(info.value)
    assert KEY_ID not in str(info.value)
    assert SECRET not in caplog.text
    assert KEY_ID not in caplog.text
