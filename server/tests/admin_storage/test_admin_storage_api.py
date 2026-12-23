"""/api/admin/storage: test, save, read and recheck, with credentials sealed at rest."""

import json
import logging
import uuid
from collections.abc import Callable
from dataclasses import asdict
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select, update
from storagekit import Actor, Backend

from keysetup import forget_keys
from openphotos.backups.restores import LONG_AGO, Restore, backup_time
from openphotos.crypto import (
    AuthError,
    MasterKey,
    open_secret,
    storage_credentials_name,
)
from openphotos.db.models import AuditLog, Job, Library, StorageConfig
from openphotos.ids import uuid7
from openphotos.keys.repo import S_BRING_BACK, S_TRASH_HOLD
from openphotos.keys.sql import SqlKeyRepository
from openphotos.library import bring_back, orphans
from openphotos.storage import MemoryStore, S3Store, StorageError

pytestmark = pytest.mark.anyio

SECRET = "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY-do-not-leak"
KEY_ID = "AKIAEXAMPLEKEY1234"
GCS_KEY = json.dumps(
    {
        "type": "service_account",
        "project_id": "p",
        "private_key_id": "abcdef0123456789zzzz",
        "private_key": "-----BEGIN PRIVATE KEY-----\nSECRETPEM-do-not-leak\n-----END PRIVATE",
        "client_email": "openphotos@p.iam.gserviceaccount.com",
    }
)


def s3_body(**overrides: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "provider": "s3",
        "bucket": "my-photos",
        "region": "eu-west-1",
        "credentials": {"accessKeyId": KEY_ID, "secretAccessKey": SECRET},
    }
    return body | overrides


async def rows(app: FastAPI) -> list[StorageConfig]:
    async with app.state.sessionmaker() as db:
        return list(await db.scalars(select(StorageConfig)))


async def audits(app: FastAPI) -> list[AuditLog]:
    async with app.state.sessionmaker() as db:
        return list(await db.scalars(select(AuditLog).order_by(AuditLog.at)))


def error_code(response: httpx.Response) -> str:
    return response.json()["detail"]["code"]


class TestOwnerOnly:
    @pytest.mark.parametrize(
        ("method", "path"),
        [
            ("GET", ""),
            ("POST", "/test"),
            ("PUT", ""),
            ("POST", "/recheck"),
            ("POST", "/bring-back"),
        ],
    )
    @pytest.mark.parametrize("role", ["admin", "member"])
    async def test_only_owners_may_use_it(
        self,
        api: httpx.AsyncClient,
        as_role: Callable[[str], None],
        backend: Backend,
        method: str,
        path: str,
        role: str,
    ) -> None:
        as_role(role)
        response = await api.request(method, f"/api/admin/storage{path}", json=s3_body())
        assert response.status_code == 403
        assert error_code(response) == "forbidden"
        assert backend.calls == []  # nothing was probed on behalf of a non-owner

    @pytest.mark.parametrize(
        ("method", "path"),
        [
            ("GET", ""),
            ("POST", "/test"),
            ("PUT", ""),
            ("POST", "/recheck"),
            ("POST", "/bring-back"),
        ],
    )
    async def test_sign_in_is_required(self, app: FastAPI, method: str, path: str) -> None:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="https://testserver",
            headers={"X-OpenPhotos-CSRF": "1"},
        ) as anonymous:
            response = await anonymous.request(method, f"/api/admin/storage{path}", json=s3_body())
        assert response.status_code in (401, 403)

    async def test_an_old_session_must_sign_in_again(
        self, api: httpx.AsyncClient, actor: Actor
    ) -> None:
        actor.session_age_hours = 24
        response = await api.get("/api/admin/storage")
        assert response.status_code == 403
        assert error_code(response) == "reauth_required"

    async def test_owner_can_read(self, api: httpx.AsyncClient) -> None:
        response = await api.get("/api/admin/storage")
        assert response.status_code == 200
        assert response.headers["cache-control"] == "no-store"


class TestTest:
    async def test_runs_the_checks_and_stores_nothing(
        self, api: httpx.AsyncClient, app: FastAPI, backend: Backend
    ) -> None:
        response = await api.post("/api/admin/storage/test", json=s3_body())
        assert response.status_code == 200
        report = response.json()
        ids = [r["id"] for r in report["results"]]
        assert ids[:3] == ["connectivity", "write", "read"]
        assert report["canSave"] is True
        assert all(r["message"] for r in report["results"])
        assert await rows(app) == []
        assert await audits(app) == []
        (settings, credentials), *_ = backend.calls
        assert settings.bucket == "my-photos"
        assert credentials is not None
        assert credentials.secret_access_key is not None
        assert credentials.secret_access_key.get_secret_value() == SECRET

    async def test_a_failing_check_is_reported_not_an_error(
        self, api: httpx.AsyncClient, backend: Backend
    ) -> None:
        backend.inspector.anonymous = True
        response = await api.post("/api/admin/storage/test", json=s3_body())
        assert response.status_code == 200
        report = response.json()
        assert report["canSave"] is False
        assert report["overall"] == "fail"
        public = next(r for r in report["results"] if r["id"] == "public_access")
        assert public["status"] == "fail"
        assert public["remediation"]

    async def test_credentials_must_match_the_provider(self, api: httpx.AsyncClient) -> None:
        wrong = s3_body(credentials={"serviceAccountJson": GCS_KEY})
        response = await api.post("/api/admin/storage/test", json=wrong)
        assert response.status_code == 400
        assert error_code(response) == "invalid_credentials"
        assert GCS_KEY not in response.text
        assert "SECRETPEM" not in response.text

    async def test_unusable_settings_are_a_clear_400(self, api: httpx.AsyncClient) -> None:
        from openphotos.storage import StorageError

        def refuse(*_: Any) -> Any:
            raise StorageError("invalid S3 settings: endpoint_url must be an http(s) URL")

        api._transport.app.state.connect = refuse  # type: ignore[attr-defined]
        response = await api.post("/api/admin/storage/test", json=s3_body(endpoint="ftp://x"))
        assert response.status_code == 400
        assert error_code(response) == "invalid_storage_settings"

    async def test_no_credentials_means_the_servers_own_identity(
        self, api: httpx.AsyncClient, backend: Backend
    ) -> None:
        body = s3_body()
        del body["credentials"]
        assert (await api.post("/api/admin/storage/test", json=body)).status_code == 200
        assert backend.calls[0][1] is None

    async def test_validation_errors_do_not_echo_credentials(self, api: httpx.AsyncClient) -> None:
        body = s3_body()
        del body["bucket"]  # the error for a missing field carries the whole object
        response = await api.post("/api/admin/storage/test", json=body)
        assert response.status_code == 422
        assert SECRET not in response.text
        assert KEY_ID not in response.text
        bad = s3_body(provider="s3", bucket="x")  # too short; the error carries the value
        response = await api.post("/api/admin/storage/test", json=bad)
        assert response.status_code == 422
        assert SECRET not in response.text


class TestSave:
    async def test_saves_sealed_credentials_after_a_successful_probe(
        self, api: httpx.AsyncClient, app: FastAPI, backend: Backend, master: MasterKey
    ) -> None:
        response = await api.put("/api/admin/storage", json=s3_body())
        assert response.status_code == 200, response.text
        out = response.json()
        assert out["configured"] is True
        assert out["source"] == "database"
        assert out["bucket"] == "my-photos"
        assert out["credentials"] == {"stored": True, "kind": "access_key", "hint": "1234"}
        assert out["report"]["canSave"] is True

        (row,) = await rows(app)
        assert row.credentials_enc is not None
        blob = bytes(row.credentials_enc)
        assert SECRET.encode() not in blob
        assert KEY_ID.encode() not in blob
        assert row.last_check_report is not None
        assert row.last_check_at is not None
        assert row.options["credentials_hint"] == "1234"
        assert SECRET not in json.dumps(row.options)
        assert SECRET not in json.dumps(row.last_check_report)

    async def test_sealed_credentials_round_trip_and_are_bound_to_the_row(
        self, api: httpx.AsyncClient, app: FastAPI, master: MasterKey, instance_id: uuid.UUID
    ) -> None:
        await api.put("/api/admin/storage", json=s3_body())
        (row,) = await rows(app)
        name = storage_credentials_name(row.id)
        opened = json.loads(
            open_secret(
                master, bytes(row.credentials_enc or b""), instance_id=instance_id, name=name
            )
        )
        assert opened["secret_access_key"] == SECRET
        assert opened["access_key_id"] == KEY_ID
        # Moved to another row or another instance, the blob does not open.
        with pytest.raises(AuthError):
            open_secret(
                master,
                bytes(row.credentials_enc or b""),
                instance_id=instance_id,
                name=storage_credentials_name(uuid.uuid4()),
            )
        with pytest.raises(AuthError):
            open_secret(
                master, bytes(row.credentials_enc or b""), instance_id=uuid.uuid4(), name=name
            )

    async def test_gcs_service_account_is_sealed_with_its_own_hint(
        self, api: httpx.AsyncClient, app: FastAPI
    ) -> None:
        body = {
            "provider": "gcs",
            "bucket": "my-gcs-photos",
            "credentials": {"serviceAccountJson": GCS_KEY},
        }
        response = await api.put("/api/admin/storage", json=body)
        assert response.status_code == 200, response.text
        assert response.json()["credentials"] == {
            "stored": True,
            "kind": "service_account",
            "hint": "zzzz",
        }
        assert "SECRETPEM" not in response.text
        (row,) = await rows(app)
        assert b"SECRETPEM" not in bytes(row.credentials_enc or b"")

    async def test_a_failed_check_blocks_saving(
        self, api: httpx.AsyncClient, app: FastAPI, backend: Backend
    ) -> None:
        backend.inspector.set("public_access", "fail", "bucket is public")
        response = await api.put("/api/admin/storage", json=s3_body())
        assert response.status_code == 422
        detail = response.json()["detail"]
        assert detail["code"] == "storage_check_failed"
        assert "public_access" in detail["message"]
        assert detail["report"]["canSave"] is False
        assert SECRET not in response.text
        assert await rows(app) == []
        assert await audits(app) == []

    async def test_a_publicly_readable_bucket_blocks_saving(
        self, api: httpx.AsyncClient, app: FastAPI, backend: Backend
    ) -> None:
        backend.inspector.anonymous = True
        response = await api.put("/api/admin/storage", json=s3_body())
        assert response.status_code == 422
        assert await rows(app) == []

    async def test_unreachable_bucket_blocks_saving(
        self, api: httpx.AsyncClient, app: FastAPI, backend: Backend
    ) -> None:
        from openphotos.storage import PermissionDenied

        async def deny(*_: Any, **__: Any) -> Any:
            raise PermissionDenied("S3 put failed (HTTP 403, AccessDenied)")

        backend.store.put = deny  # type: ignore[method-assign]
        response = await api.put("/api/admin/storage", json=s3_body())
        assert response.status_code == 422
        assert "connectivity" in response.json()["detail"]["message"]
        assert await rows(app) == []

    async def test_warnings_do_not_block_saving_and_are_kept_in_the_report(
        self, api: httpx.AsyncClient, backend: Backend
    ) -> None:
        backend.inspector.set("versioning", "warn", "versioning is on")
        backend.inspector.set("lifecycle", "unknown", "cannot read rules")
        response = await api.put("/api/admin/storage", json=s3_body())
        assert response.status_code == 200
        report = response.json()["report"]
        assert report["overall"] == "warn"
        assert report["counts"]["warn"] == 1
        got = (await api.get("/api/admin/storage")).json()["report"]
        assert got["counts"]["warn"] == 1

    async def test_saving_again_updates_the_single_row(
        self, api: httpx.AsyncClient, app: FastAPI
    ) -> None:
        await api.put("/api/admin/storage", json=s3_body())
        (first,) = await rows(app)
        response = await api.put("/api/admin/storage", json=s3_body(region="eu-central-1"))
        assert response.status_code == 200
        (second,) = await rows(app)
        assert second.id == first.id
        assert second.region == "eu-central-1"

    async def test_keep_credentials_reuses_the_saved_ones(
        self, api: httpx.AsyncClient, app: FastAPI, backend: Backend
    ) -> None:
        await api.put("/api/admin/storage", json=s3_body())
        body = s3_body(region="us-east-2", keepCredentials=True)
        del body["credentials"]
        response = await api.put("/api/admin/storage", json=body)
        assert response.status_code == 200, response.text
        assert response.json()["credentials"]["hint"] == "1234"
        creds = backend.calls[-1][1]
        assert creds is not None
        assert creds.access_key_id is not None
        assert creds.access_key_id.get_secret_value() == KEY_ID

    async def test_keep_credentials_without_saved_ones_is_refused(
        self, api: httpx.AsyncClient
    ) -> None:
        body = s3_body(keepCredentials=True)
        del body["credentials"]
        response = await api.put("/api/admin/storage", json=body)
        assert response.status_code == 400
        assert error_code(response) == "no_stored_credentials"

    async def test_switching_to_ambient_credentials_clears_the_saved_ones(
        self, api: httpx.AsyncClient, app: FastAPI
    ) -> None:
        await api.put("/api/admin/storage", json=s3_body())
        body = s3_body()
        del body["credentials"]
        response = await api.put("/api/admin/storage", json=body)
        assert response.json()["credentials"] == {"stored": False, "kind": "ambient", "hint": None}
        (row,) = await rows(app)
        assert row.credentials_enc is None

    async def test_saving_reloads_the_runtime_store(
        self, api: httpx.AsyncClient, app: FastAPI
    ) -> None:
        await api.put("/api/admin/storage", json=s3_body(endpoint="http://minio.test:9000"))
        store = await app.state.storage.get()
        assert isinstance(store, S3Store)
        assert store.config.bucket == "my-photos"
        assert store.config.endpoint_url == "http://minio.test:9000"
        assert store.config.access_key_id is not None
        assert store.config.access_key_id.get_secret_value() == KEY_ID  # unsealed at runtime
        assert await app.state.storage.get() is store  # cached
        await api.put("/api/admin/storage", json=s3_body(bucket="other-bucket"))
        again = await app.state.storage.get()
        assert again is not store
        assert again.config.bucket == "other-bucket"  # type: ignore[attr-defined]

    async def test_env_settings_are_the_fallback_when_nothing_is_saved(self, app: FastAPI) -> None:
        from openphotos.storage import FileStore

        assert isinstance(await app.state.storage.get(), FileStore)

    async def test_environment_managed_buckets_cannot_be_edited_here(
        self, app: FastAPI, api: httpx.AsyncClient
    ) -> None:
        app.state.settings = app.state.settings.model_copy(
            update={"storage_provider": "s3", "storage_s3_bucket": "env-bucket"}
        )
        response = await api.put("/api/admin/storage", json=s3_body())
        assert response.status_code == 409
        assert error_code(response) == "storage_managed_by_environment"
        got = (await api.get("/api/admin/storage")).json()
        assert got["source"] == "environment"
        assert got["bucket"] == "env-bucket"
        assert got["credentials"]["kind"] == "environment"


class TestChangingBucket:
    async def test_provider_and_bucket_are_locked_once_objects_exist(
        self,
        api: httpx.AsyncClient,
        app: FastAPI,
        add_object: Callable[[], Any],
    ) -> None:
        await api.put("/api/admin/storage", json=s3_body())
        await add_object()
        for change in (
            {"bucket": "another-bucket"},
            {"endpoint": "https://s3.example.test"},
            {"prefix": "photos"},
        ):
            response = await api.put("/api/admin/storage", json=s3_body(**change))
            assert response.status_code == 409, change
            assert error_code(response) == "storage_locked"
            assert "cannot change" in response.json()["detail"]["message"]
        gcs = {"provider": "gcs", "bucket": "my-photos"}
        response = await api.put("/api/admin/storage", json=gcs)
        assert error_code(response) == "storage_locked"
        (row,) = await rows(app)
        assert row.bucket == "my-photos"
        assert row.provider == "s3"

    async def test_other_settings_can_still_change_with_objects(
        self, api: httpx.AsyncClient, add_object: Callable[[], Any]
    ) -> None:
        await api.put("/api/admin/storage", json=s3_body())
        await add_object()
        new_creds = {"accessKeyId": "AKIANEWKEY0000ZZZZ", "secretAccessKey": "new-secret-value"}
        response = await api.put(
            "/api/admin/storage", json=s3_body(region="ap-south-1", credentials=new_creds)
        )
        assert response.status_code == 200
        out = response.json()
        assert out["region"] == "ap-south-1"
        assert out["credentials"]["hint"] == "ZZZZ"
        assert out["locked"] is True

    async def test_bucket_can_change_before_any_object_exists(self, api: httpx.AsyncClient) -> None:
        await api.put("/api/admin/storage", json=s3_body())
        response = await api.put("/api/admin/storage", json=s3_body(bucket="another-bucket"))
        assert response.status_code == 200
        assert response.json()["bucket"] == "another-bucket"
        assert response.json()["locked"] is False

    async def test_the_locked_flag_is_in_the_read_model(
        self, api: httpx.AsyncClient, add_object: Callable[[], Any]
    ) -> None:
        await api.put("/api/admin/storage", json=s3_body())
        assert (await api.get("/api/admin/storage")).json()["locked"] is False
        await add_object()
        assert (await api.get("/api/admin/storage")).json()["locked"] is True


class TestRead:
    async def test_nothing_configured(self, api: httpx.AsyncClient) -> None:
        out = (await api.get("/api/admin/storage")).json()
        assert out["configured"] is False
        assert out["source"] == "none"
        assert out["credentials"] == {"stored": False, "kind": None, "hint": None}

    async def test_credentials_are_never_returned(self, api: httpx.AsyncClient) -> None:
        put = await api.put("/api/admin/storage", json=s3_body())
        for response in (put, await api.get("/api/admin/storage")):
            text = response.text
            assert SECRET not in text
            assert KEY_ID not in text
            assert "secretAccessKey" not in text
            assert "credentialsEnc" not in text
            assert "sealed" not in text.lower()


class TestRecheck:
    async def test_reruns_the_checks_with_the_saved_credentials(
        self, api: httpx.AsyncClient, app: FastAPI, backend: Backend
    ) -> None:
        await api.put("/api/admin/storage", json=s3_body())
        backend.calls.clear()
        backend.inspector.set("versioning", "warn", "versioning was switched on")
        response = await api.post("/api/admin/storage/recheck")
        assert response.status_code == 200, response.text
        report = response.json()
        assert report["overall"] == "warn"
        (_, credentials) = backend.calls[0]
        assert credentials is not None
        assert credentials.secret_access_key is not None
        assert credentials.secret_access_key.get_secret_value() == SECRET
        (row,) = await rows(app)
        assert row.last_check_report is not None
        steps = {r["id"]: r["status"] for r in row.last_check_report["results"]}
        assert steps["versioning"] == "warn"

    async def test_a_failing_recheck_is_stored_not_raised(
        self, api: httpx.AsyncClient, app: FastAPI, backend: Backend
    ) -> None:
        await api.put("/api/admin/storage", json=s3_body())
        backend.inspector.anonymous = True
        response = await api.post("/api/admin/storage/recheck")
        assert response.status_code == 200
        assert response.json()["canSave"] is False
        (row,) = await rows(app)
        assert row.last_check_report is not None
        assert row.last_check_report["results"]

    async def test_needs_a_saved_connection(self, api: httpx.AsyncClient) -> None:
        response = await api.post("/api/admin/storage/recheck")
        assert response.status_code == 409
        assert error_code(response) == "storage_not_configured"

    async def test_the_wrong_master_key_is_reported_clearly(
        self, api: httpx.AsyncClient, app: FastAPI, instance_id: uuid.UUID
    ) -> None:
        await api.put("/api/admin/storage", json=s3_body())
        app.state.keyring.adopt(MasterKey.generate()[0], instance_id, confirmed=True)
        response = await api.post("/api/admin/storage/recheck")
        assert response.status_code == 409
        assert error_code(response) == "credentials_unreadable"
        assert SECRET not in response.text

    async def test_saving_credentials_before_key_setup_says_what_to_do(
        self, api: httpx.AsyncClient, app: FastAPI, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.delenv("OPENPHOTOS_MASTER_KEY_FILE", raising=False)
        monkeypatch.delenv("OPENPHOTOS_MASTER_KEY", raising=False)
        await forget_keys(app)
        app.state.keyring.invalidate()  # as at a fresh install: no instance, no key
        response = await api.put("/api/admin/storage", json=s3_body())
        assert response.status_code == 409
        assert error_code(response) == "setup_incomplete"
        assert await rows(app) == []
        # Nothing to seal, so the server's own cloud identity can be connected before key setup.
        body = s3_body()
        del body["credentials"]
        assert (await api.put("/api/admin/storage", json=body)).status_code == 200


class TestAuditAndLogs:
    async def test_save_and_recheck_are_audited_without_secrets(
        self, api: httpx.AsyncClient, app: FastAPI, users: dict[str, uuid.UUID]
    ) -> None:
        await api.put("/api/admin/storage", json=s3_body())
        await api.post("/api/admin/storage/recheck")
        entries = [a for a in await audits(app) if a.action.startswith("storage.")]
        assert [a.action for a in entries] == ["storage.save", "storage.recheck"]
        save = entries[0]
        assert save.actor_id == users["owner"]
        assert save.detail is not None
        assert save.detail["provider"] == "s3"
        assert save.detail["bucket"] == "my-photos"
        assert save.detail["credentials_changed"] is True
        for entry in entries:
            dumped = json.dumps(entry.detail) + str(entry.target)
            assert SECRET not in dumped
            assert KEY_ID not in dumped

    async def test_credentials_never_reach_the_log(
        self,
        api: httpx.AsyncClient,
        backend: Backend,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        caplog.set_level(logging.DEBUG)
        backend.inspector.set("versioning", "warn")
        await api.post("/api/admin/storage/test", json=s3_body())
        await api.put("/api/admin/storage", json=s3_body())
        await api.post("/api/admin/storage/recheck")
        await api.put("/api/admin/storage", json=s3_body(bucket="x"))  # a validation error
        gcs = {
            "provider": "gcs",
            "bucket": "gcs-bucket",
            "credentials": {"serviceAccountJson": GCS_KEY},
        }
        await api.put("/api/admin/storage", json=gcs)
        assert caplog.records
        text = caplog.text + "".join(str(r.args) for r in caplog.records)
        for secret in (SECRET, KEY_ID, "SECRETPEM", "abcdef0123456789zzzz"):
            assert secret not in text


class TestRuntimeCache:
    async def test_after_the_ttl_the_store_is_replaced_only_if_the_connection_changed(
        self, api: httpx.AsyncClient, app: FastAPI, master: MasterKey, instance_id: uuid.UUID
    ) -> None:
        from openphotos.storage.runtime import CACHE_TTL_S, StoreProvider

        now = [0.0]
        provider = StoreProvider(
            app.state.settings,
            app.state.sessionmaker,
            lambda: (master, instance_id),
            clock=lambda: now[0],
        )
        await api.put("/api/admin/storage", json=s3_body())
        first = await provider.get()
        assert await provider.get() is first
        now[0] += CACHE_TTL_S + 1
        assert await provider.get() is first  # with its open connections to the bucket
        await api.put("/api/admin/storage", json=s3_body(prefix="elsewhere"))  # another process
        assert await provider.get() is first
        now[0] += CACHE_TTL_S + 1
        second = await provider.get()
        assert second is not first
        assert await provider.get() is second
        await api.put("/api/admin/storage", json=s3_body(prefix="elsewhere"))  # sealed again
        now[0] += CACHE_TTL_S + 1
        third = await provider.get()
        assert third is not second
        without = s3_body()
        del without["credentials"]
        await api.put("/api/admin/storage", json=without)
        now[0] += CACHE_TTL_S + 1
        ambient = await provider.get()
        assert ambient is not third
        assert await provider.get() is ambient
        now[0] += CACHE_TTL_S + 1
        assert await provider.get() is not ambient  # the keys of the machine may have changed
        await provider.aclose()


class TestCloudflareR2:
    R2 = "https://0123456789abcdef0123456789abcdef.r2.cloudflarestorage.com"

    async def test_an_unset_checksum_mode_is_picked_per_endpoint(
        self, api: httpx.AsyncClient, app: FastAPI, backend: Backend
    ) -> None:
        body = s3_body(region="auto", endpoint=self.R2, pathStyle=True)
        response = await api.put("/api/admin/storage", json=body)
        assert response.status_code == 200, response.text
        assert response.json()["checksumMode"] == "when_required"
        assert backend.calls[-1][0].checksum_mode is None  # resolved by S3Config
        (row,) = await rows(app)
        assert row.options["checksum_mode"] is None
        assert (await api.get("/api/admin/storage")).json()["checksumMode"] == "when_required"

    async def test_an_explicit_checksum_mode_is_kept(
        self, api: httpx.AsyncClient, app: FastAPI
    ) -> None:
        body = s3_body(region="auto", endpoint=self.R2, checksumMode="when_supported")
        response = await api.put("/api/admin/storage", json=body)
        assert response.status_code == 200, response.text
        assert response.json()["checksumMode"] == "when_supported"
        (row,) = await rows(app)
        assert row.options["checksum_mode"] == "when_supported"

    async def test_other_endpoints_keep_the_sdk_default(self, api: httpx.AsyncClient) -> None:
        response = await api.put("/api/admin/storage", json=s3_body())
        assert response.json()["checksumMode"] == "when_supported"


async def test_the_owner_sees_where_the_server_runs(
    api: httpx.AsyncClient, app: FastAPI, actor: Actor, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("LOCATION", "REGION", "COUNTRY_A2"):
        monkeypatch.delenv(f"CLOUDFLARE_{name}", raising=False)
    found = (await api.get("/api/admin/storage/distance")).json()
    assert found.pop("databaseMs") > 0 and found.pop("bucketMs") >= 0
    assert found == {"location": None, "region": None, "country": None}

    app.state.store = MemoryStore()
    monkeypatch.setenv("CLOUDFLARE_LOCATION", "iad01")
    monkeypatch.setenv("CLOUDFLARE_REGION", "ENAM")
    monkeypatch.setenv("CLOUDFLARE_COUNTRY_A2", "US")
    found = (await api.get("/api/admin/storage/distance")).json()
    assert (found["location"], found["region"], found["country"]) == ("iad01", "ENAM", "US")
    assert found["bucketMs"] >= 0

    async def refuse(key: str) -> bool:
        raise StorageError("no answer")

    monkeypatch.setattr(app.state.store, "exists", refuse)
    answer = await api.get("/api/admin/storage/distance")
    assert answer.status_code == 200 and answer.json()["bucketMs"] is None

    actor.role = "admin"
    assert (await api.get("/api/admin/storage/distance")).status_code == 403
    actor.role, actor.session_age_hours = "owner", 13
    assert error_code(await api.get("/api/admin/storage/distance")) == "reauth_required"


async def test_originals_the_database_does_not_know_are_in_the_answer(
    api: httpx.AsyncClient, app: FastAPI
) -> None:
    async def held() -> Any:
        return (await api.get("/api/admin/storage")).json()["heldFiles"]

    async def last_sweep(**found: Any) -> None:
        async with app.state.sessionmaker() as db:
            await orphans.record(db, orphans.OrphanReport(False, orphans.MIN_GRACE, **found))

    assert await held() is None  # not looked yet
    await last_sweep()
    assert await held() is None  # nothing to tell
    stored = datetime(2030, 1, 5, tzinfo=UTC)
    await last_sweep(held=2, held_bytes=70, held_from=stored, held_to=stored)
    found = await held()
    assert (found["count"], found["bytes"], found["setBack"]) == (2, 70, False)
    assert datetime.fromisoformat(found["firstAt"]) == stored and found["backupId"] is None

    backup = uuid7()
    await last_sweep(missed_backups=[backup], missed=[Restore(LONG_AGO, stored)])
    found = await held()
    assert found["count"] == 0 and found["setBack"] is True and found["setBackTo"] is None
    assert found["backupId"] == str(backup)
    assert datetime.fromisoformat(found["backupAt"]) == backup_time(backup)


async def test_the_owner_ends_the_hold_on_the_trash(api: httpx.AsyncClient, app: FastAPI) -> None:
    async def shown() -> Any:
        return (await api.get("/api/admin/storage")).json()["trashHold"]

    async def answer(*signs: str) -> httpx.Response:
        return await api.post("/api/admin/storage/trash-confirm", json={"signs": signs})

    assert await shown() is None
    since = datetime(2030, 1, 5, tzinfo=UTC).isoformat()
    async with app.state.sessionmaker() as db:
        found = {"since": since, "signs": ["backup:b", "backup:a"], "set_back_to": None}
        await SqlKeyRepository(db).set_setting(S_TRASH_HOLD, found)
        await db.commit()
    hold = await shown()
    assert hold["signs"] == ["backup:a", "backup:b"] and hold["setBackTo"] is None
    assert (hold["waiting"], hold["retentionDays"]) == (0, 30)

    refused = await answer("backup:a")
    assert refused.status_code == 409
    assert refused.json()["detail"]["code"] == "trash_hold_changed"
    assert await shown() is not None
    assert (await answer(*hold["signs"])).status_code == 204
    assert await shown() is None
    async with app.state.sessionmaker() as db:
        done = select(AuditLog.action).where(AuditLog.action == "trash.confirmed")
        assert len((await db.scalars(done)).all()) == 1


async def test_the_owner_starts_bringing_files_back(
    api: httpx.AsyncClient, app: FastAPI, users: dict[str, uuid.UUID]
) -> None:
    async def shown() -> Any:
        return (await api.get("/api/admin/storage")).json()["bringBack"]

    async def jobs_become(status: str) -> int:
        async with app.state.sessionmaker() as db:
            query = update(Job).where(Job.stage == "bring-back", Job.status == "queued")
            done = await db.execute(query.values(status=status).returning(Job.id))
            await db.commit()
            return len(done.all())

    async with app.state.sessionmaker() as db:
        db.add(Library(id=uuid7(), owner_id=users["owner"], name="x"))
        await db.commit()
    assert await shown() is None
    first = await api.post("/api/admin/storage/bring-back")
    assert first.status_code == 202
    assert (first.json()["state"], first.json()["found"]) == ("running", 0)
    again = await api.post("/api/admin/storage/bring-back")
    assert again.json() == first.json() == await shown()
    assert await jobs_become("dead") == 1  # there was only one job
    assert (await shown())["state"] == "stopped"

    assert (await api.post("/api/admin/storage/bring-back")).json()["state"] == "running"
    async with app.state.sessionmaker() as db:
        run = await bring_back.current(db)
        assert run is not None
        run.finished_at, run.unknown_key = run.started_at, 2
        await SqlKeyRepository(db).set_setting(S_BRING_BACK, asdict(run))
        await db.commit()
        done = select(AuditLog.action).where(AuditLog.action == "storage.bring_back")
        assert len((await db.scalars(done)).all()) == 2
    result = await shown()
    assert (result["state"], result["unknownKey"], result["added"]) == ("done", 2, 0)
    assert "albums" not in result and "after" not in result  # nothing about whose photos they are
