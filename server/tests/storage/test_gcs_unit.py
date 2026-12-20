"""GCSStore unit tests: error mapping, redaction, settings, compose folding, signing, faults."""

import json
import logging
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import aiohttp
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from mini_gcs import BUCKET, MiniGCS
from pydantic import SecretStr
from yarl import URL

from openphotos.config import Settings
from openphotos.storage import (
    GCSConfig,
    GCSStore,
    InvalidRange,
    NotFound,
    NotSupported,
    PermissionDenied,
    PreconditionFailed,
    RetryPolicy,
    StorageConfigError,
    StorageError,
    StorageUnavailable,
    Throttled,
    create_store,
)
from openphotos.storage.gcs import map_gcs_error
from openphotos.storage.types import PartRef

SECRET = "super-secret-private-key-material"  # noqa: S105
FAST = RetryPolicy(attempts=4, base_delay_s=0.0, max_delay_s=0.0, jitter=0.0)


def response_error(status: int, reason: str = "", message: str = "provider text") -> Exception:
    info = aiohttp.RequestInfo(
        URL("https://storage.googleapis.com/x?upload_id=SECRET-URL"),
        "GET",
        {},  # type: ignore[arg-type]
        URL("https://storage.googleapis.com/x"),
    )
    body = json.dumps({"error": {"message": message, "errors": [{"reason": reason}]}})
    return aiohttp.ClientResponseError(info, (), status=status, message=f"Reason: {body}")


@pytest.mark.parametrize(
    ("status", "reason", "expected"),
    [
        (404, "notFound", NotFound),
        (412, "conditionNotMet", PreconditionFailed),
        (416, "", InvalidRange),
        (401, "", PermissionDenied),
        (403, "forbidden", PermissionDenied),
        (403, "rateLimitExceeded", Throttled),
        (429, "", Throttled),
        (500, "backendError", StorageUnavailable),
        (503, "", StorageUnavailable),
        (504, "", StorageUnavailable),
        (408, "", StorageUnavailable),
        (400, "invalid", StorageError),
        (409, "conflict", StorageError),
    ],
)
def test_http_errors_map_to_typed_errors(
    status: int, reason: str, expected: type[Exception]
) -> None:
    assert type(map_gcs_error(response_error(status, reason), "op")) is expected


def test_missing_bucket_is_not_reported_as_a_missing_object() -> None:
    err = response_error(404, "notFound", "The specified bucket does not exist.")
    mapped = map_gcs_error(err, "head")
    assert type(mapped) is StorageError
    assert "bucket" in str(mapped)


def test_retryability() -> None:
    assert map_gcs_error(response_error(503), "op").retryable
    assert map_gcs_error(response_error(429), "op").retryable
    assert not map_gcs_error(response_error(403, "forbidden"), "op").retryable
    assert not map_gcs_error(response_error(404), "op").retryable
    assert not map_gcs_error(response_error(412), "op").retryable


@pytest.mark.parametrize(
    "exc",
    [TimeoutError(), ConnectionResetError(), aiohttp.ServerDisconnectedError()],
)
def test_network_failures_are_unavailable(exc: Exception) -> None:
    assert isinstance(map_gcs_error(exc, "get"), StorageUnavailable)


def test_unreadable_credentials_are_permission_denied() -> None:
    assert isinstance(map_gcs_error(FileNotFoundError("/x/key.json"), "get"), PermissionDenied)


def test_error_text_never_includes_provider_message_or_url() -> None:
    err = response_error(403, "forbidden", f"{SECRET} https://h/?X-Goog-Signature=ab")
    assert str(map_gcs_error(err, "put")) == "GCS put failed (HTTP 403, forbidden)"
    assert str(map_gcs_error(OSError(f"cannot open {SECRET}"), "x")) == "GCS x failed: OSError"


# -- configuration and redaction ---------------------------------------------------------------


def service_account_json(private_key: str = SECRET) -> str:
    return json.dumps(
        {
            "type": "service_account",
            "project_id": "p",
            "private_key_id": "kid",
            "private_key": private_key,
            "client_email": "svc@p.iam.gserviceaccount.com",
            "token_uri": "https://oauth2.googleapis.com/token",
        }
    )


def test_reprs_do_not_leak_credentials() -> None:
    cfg = GCSConfig(bucket="b", credentials_json=SecretStr(service_account_json()))
    store = GCSStore(cfg)
    for text in (repr(cfg), str(cfg), repr(store), str(store)):
        assert SECRET not in text
        assert "svc@p" not in text


def test_settings_repr_does_not_leak_credentials() -> None:
    settings = Settings(
        storage_provider="gcs",
        storage_gcs_bucket="b",
        storage_gcs_credentials_json=SecretStr(service_account_json()),
    )
    text = repr(settings) + str(settings) + repr(settings.model_dump())
    assert SECRET not in text


def test_settings_read_credentials_from_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENPHOTOS_STORAGE_GCS_CREDENTIALS_JSON", service_account_json())
    settings = Settings()
    assert isinstance(settings.storage_gcs_credentials_json, SecretStr)
    assert SECRET not in repr(settings)


def test_config_validation_messages_do_not_leak() -> None:
    with pytest.raises(ValueError, match="not valid JSON") as info:
        GCSConfig(bucket="b", credentials_json=SecretStr(f"{{not json {SECRET}"))
    assert SECRET not in str(info.value)
    assert SECRET not in repr(info.value.__cause__)
    with pytest.raises(ValueError, match="'type'"):
        GCSConfig(bucket="b", credentials_json=SecretStr('{"private_key": "x"}'))
    with pytest.raises(ValueError, match="not both"):
        GCSConfig(
            bucket="b",
            credentials_json=SecretStr(service_account_json()),
            credentials_file=Path("k.json"),
        )
    with pytest.raises(ValueError, match="credentials"):
        GCSConfig(bucket="b", endpoint_url=f"http://user:{SECRET}@host:4443")
    with pytest.raises(ValueError, match="http"):
        GCSConfig(bucket="b", endpoint_url="ftp://host")
    with pytest.raises(ValueError, match="bucket"):
        GCSConfig(bucket="")
    with pytest.raises(ValueError, match="part_size"):
        GCSConfig(bucket="b", part_size=1024)


def test_prefix_is_normalised_and_validated() -> None:
    assert GCSConfig(bucket="b", prefix="/a/b/").prefix == "a/b/"
    assert GCSConfig(bucket="b", prefix="").prefix == ""
    with pytest.raises(Exception, match="segment"):
        GCSConfig(bucket="b", prefix="a//b")


def test_factory_builds_gcs_store_and_checks_settings() -> None:
    store = create_store(Settings(storage_provider="gcs", storage_gcs_bucket="bkt"))
    assert isinstance(store, GCSStore)
    with pytest.raises(StorageConfigError, match="BUCKET"):
        create_store(Settings(storage_provider="gcs"))
    with pytest.raises(StorageConfigError, match="not both"):
        create_store(
            Settings(
                storage_provider="gcs",
                storage_gcs_bucket="b",
                storage_gcs_credentials_json=SecretStr(service_account_json()),
                storage_gcs_credentials_file=Path("k.json"),
            )
        )
    with pytest.raises(StorageConfigError) as info:
        create_store(
            Settings(
                storage_provider="gcs",
                storage_gcs_bucket="b",
                storage_gcs_credentials_json=SecretStr(f"{SECRET} is not json"),
            )
        )
    assert SECRET not in str(info.value)


def test_gcs_is_allowed_in_production() -> None:
    store = create_store(
        Settings(environment="production", storage_provider="gcs", storage_gcs_bucket="bkt")
    )
    assert isinstance(store, GCSStore)


@pytest.mark.anyio
async def test_unreadable_credentials_file_is_permission_denied(tmp_path: Path) -> None:
    store = GCSStore(GCSConfig(bucket="b", credentials_file=tmp_path / "missing.json"))
    with pytest.raises(PermissionDenied) as info:
        await store.head("a/b")
    assert str(tmp_path) not in str(info.value)


@pytest.mark.anyio
async def test_malformed_credentials_file_is_refused_not_ignored(tmp_path: Path) -> None:
    # The client library would silently fall back to the metadata server on a broken document.
    key_file = tmp_path / "key.json"
    key_file.write_text(f"{SECRET} {{", encoding="utf-8")
    store = GCSStore(GCSConfig(bucket="b", credentials_file=key_file))
    with pytest.raises(PermissionDenied) as info:
        await store.head("a/b")
    assert SECRET not in str(info.value)


# -- fault injection and compose folding -------------------------------------------------------


@pytest.fixture
def gcs() -> Iterator[MiniGCS]:
    with MiniGCS() as server:
        yield server


def store_on(server: MiniGCS, **kw: Any) -> GCSStore:
    return GCSStore(GCSConfig(bucket=BUCKET, endpoint_url=server.url, **kw), retry_policy=FAST)


@pytest.mark.anyio
async def test_transient_failures_are_retried_then_succeed(gcs: MiniGCS) -> None:
    async with store_on(gcs) as store:
        await store.put("a/b", b"x", content_type="text/plain")
        gcs.requests.clear()
        gcs.fail_next = [503, 500]
        info = await store.head("a/b")
    assert info is not None
    assert info.content_type == "text/plain"
    assert len(gcs.requests) == 3


@pytest.mark.anyio
async def test_retries_run_out_and_surface_a_typed_error(gcs: MiniGCS) -> None:
    gcs.fail_next = [429] * 10
    async with store_on(gcs) as store:
        with pytest.raises(Throttled):
            await store.list_page("a/")
    assert len(gcs.requests) == FAST.attempts


@pytest.mark.anyio
async def test_permanent_failures_are_not_retried(gcs: MiniGCS) -> None:
    gcs.fail_next = [403] * 3
    async with store_on(gcs) as store:
        with pytest.raises(PermissionDenied):
            await store.head("a/b")
    assert len(gcs.requests) == 1


@pytest.mark.anyio
async def test_each_part_is_retried_on_its_own(gcs: MiniGCS) -> None:
    async with store_on(gcs) as store:
        upload_id = await store.create_multipart("a/b")
        gcs.requests.clear()
        gcs.fail_next = [500]  # hits the upload's marker lookup, which is retried by itself
        ref = await store.upload_part("a/b", upload_id, 1, b"data")
    assert ref.part_number == 1
    methods = [m for m, _ in gcs.requests]
    assert methods.count("GET") == 2  # failed marker lookup, then the retry
    assert methods.count("POST") == 1  # the part itself is sent once


@pytest.mark.anyio
async def test_invalid_keys_are_rejected_before_any_request(gcs: MiniGCS) -> None:
    async with store_on(gcs) as store:
        with pytest.raises(StorageError):
            await store.delete(["ok/key", "../bad"])
    assert gcs.requests == []


@pytest.mark.anyio
async def test_failed_requests_do_not_log_credentials(
    gcs: MiniGCS, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    gcs.fail_next = [403]
    cfg = GCSConfig(
        bucket=BUCKET,
        endpoint_url=gcs.url,
        credentials_json=SecretStr(service_account_json()),
    )
    async with GCSStore(cfg, retry_policy=FAST) as store:
        with pytest.raises(PermissionDenied) as info:
            await store.head("a/b")
    assert SECRET not in str(info.value)
    assert SECRET not in caplog.text


@pytest.mark.anyio
async def test_more_than_32_parts_are_composed_in_levels_and_cleaned_up(gcs: MiniGCS) -> None:
    count = 70  # 3 intermediate composites of up to 32, then the final compose
    async with store_on(gcs, prefix="p/") as store:
        upload_id = await store.create_multipart("big", content_type="video/mp4")
        refs: list[PartRef] = []
        for n in range(1, count + 1):
            refs.append(await store.upload_part("big", upload_id, n, f"[{n}]".encode()))
        gcs.requests.clear()
        info = await store.complete_multipart("big", upload_id, refs)
        expected = "".join(f"[{n}]" for n in range(1, count + 1)).encode()
        assert info.size == len(expected)
        assert info.content_type == "video/mp4"
        stream = await store.get("big")
        assert b"".join([c async for c in stream]) == expected
    composes = [p for m, p in gcs.requests if m == "POST" and p.endswith("/compose")]
    assert len(composes) == 4
    assert sorted(gcs.objects) == ["p/big"]  # parts, intermediates and marker are all gone


@pytest.mark.anyio
async def test_if_absent_put_through_compose_fails_cleanly(gcs: MiniGCS) -> None:
    async with store_on(gcs) as store:
        await store.put("k", b"first")
        upload_id = await store.create_multipart("k")
        ref = await store.upload_part("k", upload_id, 1, b"second")
        with pytest.raises(PreconditionFailed):
            await store._complete("k", upload_id, [ref], True)  # noqa: SLF001
        # the rejected completion leaves the upload usable and the old object intact
        await store.complete_multipart("k", upload_id, [ref])
        stream = await store.get("k")
        assert b"".join([c async for c in stream]) == b"second"


@pytest.mark.anyio
async def test_temp_area_cannot_collide_with_user_keys(gcs: MiniGCS) -> None:
    async with store_on(gcs) as store:
        upload_id = await store.create_multipart("x")
        await store.upload_part("x", upload_id, 1, b"data")
        assert [i async for i in store.list()] == []
        assert any("!mpu/" in name for name in gcs.objects)
        await store.abort_multipart("x", upload_id)
        assert gcs.objects == {}


@pytest.mark.anyio
async def test_foreign_objects_are_not_listed(gcs: MiniGCS) -> None:
    gcs._store("folder/", b"", "text/plain")  # noqa: SLF001 - a console "folder" marker
    gcs._store("good/key", b"x", "text/plain")  # noqa: SLF001
    async with store_on(gcs) as store:
        assert [i.key async for i in store.list()] == ["good/key"]


# -- presigned URLs ----------------------------------------------------------------------------


def rsa_pem() -> str:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    return key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode()


@pytest.mark.anyio
async def test_presign_with_a_service_account_key_makes_v4_urls() -> None:
    cfg = GCSConfig(bucket="bkt", credentials_json=SecretStr(service_account_json(rsa_pem())))
    async with GCSStore(cfg) as store:
        url = await store.presign_get("o/ab/key", 300)
        put = await store.presign_put("o/ab/key", 300, content_type="Image/JPEG")
        with pytest.raises(ValueError, match="ttl_s"):
            await store.presign_get("o/ab/key", 0)
    parts = urlsplit(url)
    assert (parts.scheme, parts.netloc) == ("https", "storage.googleapis.com")
    assert parts.path == "/bkt/o/ab/key"
    query = parse_qs(parts.query)
    assert query["X-Goog-Algorithm"] == ["GOOG4-RSA-SHA256"]
    assert query["X-Goog-Expires"] == ["300"]
    assert query["X-Goog-Credential"][0].startswith("svc@p.iam.gserviceaccount.com/")
    assert len(query["X-Goog-Signature"][0]) == 512  # RSA-2048 signature, hex
    assert parse_qs(urlsplit(put).query)["X-Goog-SignedHeaders"] == ["content-type;host"]


@pytest.mark.anyio
async def test_presign_without_a_signing_key_is_not_supported() -> None:
    user = json.dumps(
        {"type": "authorized_user", "client_id": "c", "client_secret": "s", "refresh_token": "r"}
    )
    async with GCSStore(GCSConfig(bucket="b", credentials_json=SecretStr(user))) as store:
        with pytest.raises(NotSupported):
            await store.presign_get("a/b", 60)


@pytest.mark.anyio
async def test_presign_on_an_emulator_is_not_supported(gcs: MiniGCS) -> None:
    async with store_on(gcs) as store:
        with pytest.raises(NotSupported):
            await store.presign_put("a/b", 60)
