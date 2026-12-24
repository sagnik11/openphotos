"""The /api/admin/keys routes and key-error mode, with an in-memory repository.

Authentication is replaced by a fake owner here; tests/auth/test_keys_api_db.py checks the real
owner-only rule against Postgres.
"""

import uuid
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from keykit import Env, answers_for, wrong_answers

from openphotos import __version__
from openphotos.api import keys as keys_api
from openphotos.api.main import create_app
from openphotos.auth.csrf import CSRF_HEADER
from openphotos.auth.deps import Principal
from openphotos.config import Settings
from openphotos.crypto.master import MasterKey
from openphotos.db.models import User
from openphotos.ids import uuid7
from openphotos.keys import keyfile
from openphotos.keys.keyring import Keyring
from openphotos.keys.repo import MemoryKeyRepository
from openphotos.storage.memory import MemoryStore

OWNER_ID = uuid.UUID("01940000-0000-7000-8000-00000000000f")


class Ctx:
    def __init__(self, app: FastAPI, client: TestClient, repo: MemoryKeyRepository, env: Env):
        self.app = app
        self.client = client
        self.repo = repo
        self.env = env

    def post(self, path: str, json: Any = None) -> Any:
        return self.client.post(path, json=json, headers={CSRF_HEADER: "1"})


@pytest.fixture
def ctx(env: Env) -> Ctx:
    app = create_app(Settings(log_format="console", environment="test"))
    repo = MemoryKeyRepository()
    app.state.keyring = Keyring(env.mapping)
    app.state.store = MemoryStore()
    owner = Principal(
        user=User(id=OWNER_ID, email="o@example.test", display_name="O", role="owner"),
        session=None,  # type: ignore[arg-type]
    )

    async def fake_repo():  # noqa: ANN202
        yield repo

    app.dependency_overrides[keys_api.require_owner] = lambda: owner
    app.dependency_overrides[keys_api.get_key_repo] = fake_repo
    app.dependency_overrides[keys_api.get_repo_apart] = fake_repo
    return Ctx(app, TestClient(app), repo, env)


def test_routes_are_documented(ctx: Ctx) -> None:
    paths = ctx.client.get("/api/openapi.json").json()["paths"]
    for path in (
        "/api/admin/keys",
        "/api/admin/keys/state",
        "/api/admin/keys/setup",
        "/api/admin/keys/challenge",
        "/api/admin/keys/confirm",
        "/api/admin/keys/rotation",
        "/api/admin/keys/rotation/confirm",
        "/api/admin/keys/rotation/cleanup",
        "/api/admin/keys/libraries/{library_id}/rotate",
    ):
        assert path in paths


def test_setup_confirm_rotate_over_http(ctx: Ctx) -> None:
    library_id = uuid7()
    ctx.repo.add_library(library_id)

    status = ctx.client.get("/api/admin/keys").json()
    assert status["status"] == "setup_required"

    # CSRF applies to these routes like to every other.
    assert ctx.client.post("/api/admin/keys/setup").status_code == 403

    response = ctx.post("/api/admin/keys/setup")
    assert response.status_code == 201, response.text
    assert response.headers["cache-control"] == "no-store"
    body = response.json()
    kit = body["kit"]
    assert MasterKey.from_kit(kit).key_id_hex == body["masterKeyId"]
    assert body["keyFile"] == str(ctx.env.key_file)
    assert "nobody can recover your photos" in body["warning"]
    groups = tuple(body["challenge"]["groups"])
    assert body["challenge"]["purpose"] == "setup"
    assert ctx.post("/api/admin/keys/setup").status_code == 409

    # The kit is never returned again.
    status = ctx.client.get("/api/admin/keys")
    assert kit not in status.text
    assert status.json()["status"] == "kit_unconfirmed"
    assert status.json()["challenge"]["groups"] == list(groups)
    challenge = ctx.post("/api/admin/keys/challenge")
    assert challenge.status_code == 200 and kit not in challenge.text

    wrong = ctx.post("/api/admin/keys/confirm", {"groups": wrong_answers(kit, groups)})
    assert wrong.status_code == 400
    assert wrong.json()["detail"]["code"] == "kit_mismatch"
    assert ctx.post("/api/admin/keys/confirm", {"groups": ["A"]}).status_code == 422

    ok = ctx.post("/api/admin/keys/confirm", {"groups": answers_for(kit, groups)})
    assert ok.status_code == 200, ok.text
    assert ok.json()["status"] == "ready"
    assert ok.json()["kitConfirmedAt"] is not None

    # Library key rotation.
    rotated = ctx.post(f"/api/admin/keys/libraries/{library_id}/rotate")
    assert rotated.status_code == 200, rotated.text
    assert rotated.json() == {"libraryId": str(library_id), "version": 2}
    assert ctx.post(f"/api/admin/keys/libraries/{uuid7()}/rotate").status_code == 404

    # Master-key rotation.
    prepared = ctx.post("/api/admin/keys/rotation")
    assert prepared.status_code == 201, prepared.text
    assert prepared.headers["cache-control"] == "no-store"
    new_kit = prepared.json()["kit"]
    new_groups = tuple(prepared.json()["challenge"]["groups"])
    assert new_kit != kit
    committed = ctx.post(
        "/api/admin/keys/rotation/confirm", {"groups": answers_for(new_kit, new_groups)}
    )
    assert committed.status_code == 200, committed.text
    assert committed.json()["masterKeyId"] == prepared.json()["masterKeyId"]
    assert committed.json()["previousKeyFilePresent"] is True
    assert new_kit not in committed.text
    cleaned = ctx.post("/api/admin/keys/rotation/cleanup")
    assert cleaned.json()["previousKeyFilePresent"] is False

    ack = ctx.client.put(
        "/api/admin/keys/acknowledgements",
        json={"diskEncryption": True},
        headers={CSRF_HEADER: "1"},
    )
    assert ack.json()["diskEncryptionAck"] is True


def test_abandon_rotation_over_http(ctx: Ctx) -> None:
    body = ctx.post("/api/admin/keys/setup").json()
    groups = tuple(body["challenge"]["groups"])
    ctx.post("/api/admin/keys/confirm", {"groups": answers_for(body["kit"], groups)})
    ctx.post("/api/admin/keys/rotation")
    assert keyfile.next_path(ctx.env.key_file).exists()
    response = ctx.client.delete("/api/admin/keys/rotation", headers={CSRF_HEADER: "1"})
    assert response.status_code == 204
    assert not keyfile.next_path(ctx.env.key_file).exists()


def test_a_new_kit_outlasts_other_tabs_and_a_restart(ctx: Ctx) -> None:
    """The owner has saved the new kit and has not typed its groups yet."""
    body = ctx.post("/api/admin/keys/setup").json()
    groups = tuple(body["challenge"]["groups"])
    ctx.post("/api/admin/keys/confirm", {"groups": answers_for(body["kit"], groups)})
    prepared = ctx.post("/api/admin/keys/rotation").json()

    def look() -> None:
        for path in ("/api/admin/keys", "/api/admin/keys/state"):
            ctx.app.state.keyring.announce()  # so that this read has to check the keys
            assert ctx.client.get(path).status_code == 200
        assert ctx.client.get("/api/admin/keys").json()["rotation"] == "prepared"

    look()
    ctx.app.state.keyring = Keyring(ctx.env.mapping)
    look()
    answers = answers_for(prepared["kit"], tuple(prepared["challenge"]["groups"]))
    done = ctx.post("/api/admin/keys/rotation/confirm", {"groups": answers})
    assert done.status_code == 200, done.text
    assert done.json()["masterKeyId"] == prepared["masterKeyId"]


def test_key_error_mode_serves_only_health(ctx: Ctx) -> None:
    import anyio

    body = ctx.post("/api/admin/keys/setup").json()
    # The process restarts with the wrong key file.
    ctx.env.key_file.unlink()
    _, other = MasterKey.generate()
    keyfile.write_kit_file(ctx.env.key_file, other, instance_id="x", master_key_id="y")
    keyring = Keyring(ctx.env.mapping)
    ctx.app.state.keyring = keyring
    anyio.run(keyring.check, ctx.repo)
    assert keyring.status.code == "master_key_mismatch"

    health = ctx.client.get("/api/health")
    assert health.status_code == 503
    assert health.json()["code"] == "master_key_mismatch"
    assert health.json()["version"] == __version__
    assert body["masterKeyId"] in health.json()["message"]
    for method, path in (
        ("GET", "/api/me"),
        ("GET", "/api/admin/keys"),
        ("GET", "/api/admin/audit-log"),
        ("POST", "/api/admin/keys/setup"),
    ):
        response = ctx.client.request(method, path, headers={CSRF_HEADER: "1"})
        assert response.status_code == 503, path
        assert response.json()["detail"]["code"] == "master_key_mismatch"
    assert ctx.client.get("/api/openapi.json").status_code == 200
    assert other not in health.text


def test_health_is_plain_when_keys_are_fine(ctx: Ctx) -> None:
    response = ctx.client.get("/api/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "version": __version__}


def test_routes_that_need_keys_refuse_until_setup_is_complete(ctx: Ctx) -> None:
    from fastapi import Depends

    @ctx.app.get("/api/test-needs-keys")
    async def needs_keys(keyring: Keyring = Depends(keys_api.require_keys_ready)) -> dict[str, str]:  # noqa: B008
        return {"ok": "yes"}

    response = ctx.client.get("/api/test-needs-keys")
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "setup_incomplete"
    body = ctx.post("/api/admin/keys/setup").json()
    assert ctx.client.get("/api/test-needs-keys").status_code == 409  # kit not confirmed yet
    groups = tuple(body["challenge"]["groups"])
    ctx.post("/api/admin/keys/confirm", {"groups": answers_for(body["kit"], groups)})
    assert ctx.client.get("/api/test-needs-keys").json() == {"ok": "yes"}


def test_external_key_mode_over_http(ctx: Ctx) -> None:
    """CF-2: with OPENPHOTOS_MASTER_KEY set (no key file), setup registers that key, returns no
    kit, and the owner confirms two groups of the kit `openphotos keys init` printed."""
    master, kit = MasterKey.generate()
    ctx.env.inline(kit)
    library_id = uuid7()
    ctx.repo.add_library(library_id)

    status = ctx.client.get("/api/admin/keys").json()
    assert status["status"] == "setup_required"
    assert status["keySource"] == "environment"
    assert status["keyFile"] is None
    assert status["masterKeyId"] == master.key_id_hex
    assert status["diskEncryptionAckRequired"] is False

    response = ctx.post("/api/admin/keys/setup")
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["kit"] is None and body["keyFile"] is None and body["external"] is True
    assert body["masterKeyId"] == master.key_id_hex
    assert kit not in response.text
    assert not ctx.env.key_file.exists()
    groups = tuple(body["challenge"]["groups"])

    assert ctx.client.get("/api/admin/keys").json()["status"] == "kit_unconfirmed"
    wrong = ctx.post("/api/admin/keys/confirm", {"groups": wrong_answers(kit, groups)})
    assert wrong.status_code == 400
    ok = ctx.post("/api/admin/keys/confirm", {"groups": answers_for(kit, groups)})
    assert ok.status_code == 200, ok.text
    assert ok.json()["status"] == "ready"
    assert kit not in ok.text

    # Rotation needs a second secret: a clear 409, and nothing changes.
    rotation = ctx.post("/api/admin/keys/rotation")
    assert rotation.status_code == 409
    detail = rotation.json()["detail"]
    assert detail["code"] == "master_key_external"
    assert "OPENPHOTOS_MASTER_KEY_NEXT" in detail["message"]
    assert ctx.post("/api/admin/keys/rotation/finish").status_code == 409
    assert ctx.post("/api/admin/keys/rotation/cleanup").status_code == 409
    abandon = ctx.client.delete("/api/admin/keys/rotation", headers={CSRF_HEADER: "1"})
    assert abandon.status_code == 409
    assert ctx.client.get("/api/admin/keys").json()["status"] == "ready"
    # Library keys still rotate: they are wrapped under the master key, which stays.
    assert ctx.post(f"/api/admin/keys/libraries/{library_id}/rotate").status_code == 200


def test_file_mode_reports_its_key_file(ctx: Ctx) -> None:
    status = ctx.client.get("/api/admin/keys").json()
    assert status["keySource"] == "file"
    assert status["keyFile"] == str(ctx.env.key_file)
    state = ctx.client.get("/api/admin/keys/state").json()
    assert state == {k: status[k] for k in ("status", "masterKeyId", "keyFile", "keySource")}
    assert status["diskEncryptionAckRequired"] is True
    body = ctx.post("/api/admin/keys/setup").json()
    assert body["external"] is False and body["kit"]
