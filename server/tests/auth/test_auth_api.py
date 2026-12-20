"""API tests for /api/auth: setup, sign-in, lockout, sessions, CSRF, password change.

These need Postgres (see conftest); they skip locally without one and run in CI.
"""

import json
from datetime import UTC, datetime, timedelta

import anyio
import httpx
import pytest
from authkit import (
    MEMBER_EMAIL,
    MEMBER_PASSWORD,
    OWNER_EMAIL,
    OWNER_PASSWORD,
    TEST_SETUP_TOKEN,
    ClientFactory,
    audit_actions,
    error_code,
    execute,
    join,
    login,
    scalars,
    session_cookie,
    setup_owner,
)
from fastapi import FastAPI
from sqlalchemy import select, update

from openphotos.api.main import create_app
from openphotos.auth import passwords
from openphotos.auth.cookies import SECURE_NAME
from openphotos.auth.tokens import hash_token
from openphotos.config import Settings
from openphotos.db.models import AuditLog, AuthThrottle, Library, User
from openphotos.db.models import Session as AuthSession

pytestmark = pytest.mark.anyio


def _now() -> datetime:
    return datetime.now(UTC)


def _setup_body(**overrides: object) -> dict[str, object]:
    body: dict[str, object] = {
        "setupToken": TEST_SETUP_TOKEN,
        "email": OWNER_EMAIL,
        "displayName": "Dev",
        "password": OWNER_PASSWORD,
    }
    body.update(overrides)
    return body


# --- Setup ------------------------------------------------------------------------------------


async def test_setup_status_reports_open_then_closed(api: httpx.AsyncClient) -> None:
    status = (await api.get("/api/auth/setup")).json()
    assert status == {"needsSetup": True, "setupTokenRequired": True}
    await setup_owner(api)
    assert (await api.get("/api/auth/setup")).json()["needsSetup"] is False


async def test_setup_creates_owner_library_and_session(
    app: FastAPI, api: httpx.AsyncClient
) -> None:
    response = await api.post("/api/auth/setup", json=_setup_body(email="  Owner@Example.TEST "))
    assert response.status_code == 201, response.text
    me = response.json()
    assert me["role"] == "owner"
    assert me["email"] == OWNER_EMAIL  # trimmed and lowercased
    assert me["libraryId"]
    assert response.headers["cache-control"] == "no-store"

    set_cookie = response.headers["set-cookie"]
    assert set_cookie.startswith(f"{SECURE_NAME}=")
    for flag in ("httponly", "secure", "samesite=lax", "path=/"):
        assert flag in set_cookie.lower()

    assert (await api.get("/api/auth/me")).json()["id"] == me["id"]
    libraries = await scalars(app, select(Library))
    assert [str(lib.owner_id) for lib in libraries] == [me["id"]]
    users = await scalars(app, select(User))
    assert (users[0].password_hash or "").startswith("$argon2id$")
    assert "setup.complete" in await audit_actions(app)


async def test_setup_stores_only_the_session_token_hash(
    app: FastAPI, api: httpx.AsyncClient
) -> None:
    await setup_owner(api)
    token = session_cookie(api)
    (row,) = await scalars(app, select(AuthSession))
    assert row.token_hash == hash_token(token)
    assert token.encode() not in row.token_hash


@pytest.mark.parametrize("token", [None, "wrong-token-wrong-token-wrong"])
async def test_setup_needs_the_setup_token(
    app: FastAPI, api: httpx.AsyncClient, token: str | None
) -> None:
    response = await api.post("/api/auth/setup", json=_setup_body(setupToken=token))
    assert response.status_code == 403
    assert error_code(response) == "invalid_setup_token"
    assert await scalars(app, select(User)) == []
    assert "setup.failure" in await audit_actions(app)


async def test_setup_is_closed_once_an_owner_exists(app: FastAPI, clients: ClientFactory) -> None:
    await setup_owner(clients())
    response = await clients().post(
        "/api/auth/setup", json=_setup_body(email="intruder@example.test")
    )
    assert response.status_code == 409
    assert error_code(response) == "setup_complete"
    assert len(await scalars(app, select(User))) == 1


async def test_concurrent_setups_create_exactly_one_owner(
    app: FastAPI, clients: ClientFactory
) -> None:
    results: list[int] = []

    async def attempt(email: str) -> None:
        response = await clients().post("/api/auth/setup", json=_setup_body(email=email))
        results.append(response.status_code)

    async with anyio.create_task_group() as tg:
        for i in range(4):
            tg.start_soon(attempt, f"owner{i}@example.test")

    assert sorted(results) == [201, 409, 409, 409]
    assert len(await scalars(app, select(User))) == 1
    assert len(await scalars(app, select(Library))) == 1


@pytest.mark.parametrize(
    ("password", "code"),
    [("too-short-1", "password_too_short"), ("Password1234!", "password_too_common")],
)
async def test_setup_enforces_the_password_policy(
    api: httpx.AsyncClient, password: str, code: str
) -> None:
    response = await api.post("/api/auth/setup", json=_setup_body(password=password))
    assert response.status_code == 400
    assert error_code(response) == code


async def test_setup_token_can_be_switched_off(settings: Settings) -> None:
    app = create_app(settings.model_copy(update={"setup_token_required": False}))
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="https://testserver",
            headers={"X-OpenPhotos-CSRF": "1"},
        ) as client:
            response = await client.post("/api/auth/setup", json=_setup_body(setupToken=None))
            assert response.status_code == 201, response.text
    finally:
        await app.state.engine.dispose()


async def test_setup_token_attempts_are_rate_limited(api: httpx.AsyncClient) -> None:
    for _ in range(11):
        response = await api.post("/api/auth/setup", json=_setup_body(setupToken="nope" * 5))
        assert response.status_code == 403
    response = await api.post("/api/auth/setup", json=_setup_body())
    assert response.status_code == 429
    assert int(response.headers["retry-after"]) > 0


# --- Sign-in ----------------------------------------------------------------------------------


async def test_login_success_sets_cookie_and_audits(app: FastAPI, clients: ClientFactory) -> None:
    await setup_owner(clients())
    client = clients()
    response = await login(client, "OWNER@example.test", OWNER_PASSWORD)
    assert response.status_code == 200, response.text
    assert response.json()["email"] == OWNER_EMAIL
    assert (await client.get("/api/auth/me")).status_code == 200
    assert "auth.login.success" in await audit_actions(app)


async def test_wrong_password_and_unknown_user_look_the_same(
    app: FastAPI, clients: ClientFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    await setup_owner(clients())
    calls: list[str] = []
    original = passwords.verify_password_sync

    def counting(stored_hash: str, password: str) -> bool:
        calls.append(stored_hash)
        return original(stored_hash, password)

    monkeypatch.setattr(passwords, "verify_password_sync", counting)

    wrong = await login(clients(), OWNER_EMAIL, "not-the-password-123")
    unknown = await login(clients(), "nobody@example.test", "not-the-password-123")
    assert wrong.status_code == unknown.status_code == 401
    assert wrong.json() == unknown.json()
    assert error_code(wrong) == "invalid_credentials"
    assert "set-cookie" not in wrong.headers and "set-cookie" not in unknown.headers
    # Both paths run exactly one argon2 verification with the same parameters.
    assert len(calls) == 2
    assert calls[0].split("$")[3] == calls[1].split("$")[3]

    failures = [r for r in await scalars(app, select(AuditLog)) if r.action == "auth.login.failure"]
    assert len(failures) == 2
    for row in failures:
        assert "nobody" not in json.dumps(row.detail)
        assert row.detail["reason"] == "invalid_credentials"


async def test_account_lockout_and_backoff(app: FastAPI, clients: ClientFactory) -> None:
    await setup_owner(clients())
    client = clients()
    for _ in range(6):  # five free failures, the sixth starts a 30 s lock
        assert (await login(client, OWNER_EMAIL, "wrong-password-0000")).status_code == 401

    locked = await login(client, OWNER_EMAIL, OWNER_PASSWORD)  # even the right password
    assert locked.status_code == 429
    assert error_code(locked) == "rate_limited"
    assert 0 < int(locked.headers["retry-after"]) <= 30

    # The lock runs out; the next failure locks for twice as long.
    await execute(app, update(AuthThrottle).values(locked_until=_now() - timedelta(seconds=1)))
    assert (await login(client, OWNER_EMAIL, "wrong-password-0000")).status_code == 401
    again = await login(client, OWNER_EMAIL, OWNER_PASSWORD)
    assert again.status_code == 429
    assert 30 < int(again.headers["retry-after"]) <= 60

    # After the lock, the right password works and clears the account counter.
    await execute(app, update(AuthThrottle).values(locked_until=_now() - timedelta(seconds=1)))
    assert (await login(client, OWNER_EMAIL, OWNER_PASSWORD)).status_code == 200
    keys = [r.key for r in await scalars(app, select(AuthThrottle))]
    assert not any(k.startswith("login-account:") for k in keys)
    assert any(k.startswith("login-address:") for k in keys)  # the address counter remains


async def test_unknown_accounts_lock_out_identically(clients: ClientFactory) -> None:
    client = clients()
    for _ in range(6):
        assert (await login(client, "ghost@example.test", "wrong-password-0000")).status_code == 401
    response = await login(client, "ghost@example.test", "wrong-password-0000")
    assert response.status_code == 429


async def test_address_lockout_spans_accounts(app: FastAPI, clients: ClientFactory) -> None:
    await setup_owner(clients())
    attacker = clients(ip="198.51.100.7")
    for i in range(21):  # twenty free failures from one address, then a lock
        response = await login(attacker, f"user{i}@example.test", "wrong-password-0000")
        assert response.status_code == 401
    blocked = await login(attacker, OWNER_EMAIL, OWNER_PASSWORD)
    assert blocked.status_code == 429
    # Another address is unaffected.
    assert (await login(clients(ip="192.0.2.50"), OWNER_EMAIL, OWNER_PASSWORD)).status_code == 200


async def test_disabled_user_cannot_sign_in(app: FastAPI, clients: ClientFactory) -> None:
    await setup_owner(clients())
    await execute(app, update(User).values(disabled_at=_now()))
    wrong = await login(clients(), OWNER_EMAIL, "wrong-password-0000")
    assert wrong.status_code == 401  # a guesser learns nothing
    right = await login(clients(), OWNER_EMAIL, OWNER_PASSWORD)
    assert right.status_code == 403
    assert error_code(right) == "account_disabled"
    assert "set-cookie" not in right.headers


async def test_login_rotates_an_existing_session(app: FastAPI, api: httpx.AsyncClient) -> None:
    await setup_owner(api)
    first = session_cookie(api)
    assert (await login(api, OWNER_EMAIL, OWNER_PASSWORD)).status_code == 200
    second = session_cookie(api)
    assert first != second
    rows = await scalars(app, select(AuthSession).where(AuthSession.revoked_at.is_(None)))
    assert [r.token_hash for r in rows] == [hash_token(second)]


# --- Sessions ---------------------------------------------------------------------------------


def _client_with_cookie(
    clients: ClientFactory, token: str, *, csrf: bool = True
) -> httpx.AsyncClient:
    client = clients(csrf=csrf)
    client.headers["Cookie"] = f"{SECURE_NAME}={token}"
    return client


async def test_unauthenticated_requests_get_401(api: httpx.AsyncClient) -> None:
    for path in ("/api/auth/me", "/api/auth/sessions", "/api/users"):
        response = await api.get(path)
        assert response.status_code == 401
        assert error_code(response) == "unauthenticated"


async def test_unknown_session_token_is_rejected(clients: ClientFactory) -> None:
    client = _client_with_cookie(clients, "A" * 43)
    assert (await client.get("/api/auth/me")).status_code == 401


async def test_logout_ends_the_session(clients: ClientFactory) -> None:
    client = clients()
    await setup_owner(client)
    token = session_cookie(client)
    response = await client.post("/api/auth/logout")
    assert response.status_code == 204
    assert "max-age=0" in response.headers["set-cookie"].lower()
    assert (await client.get("/api/auth/me")).status_code == 401
    replay = _client_with_cookie(clients, token)
    assert (await replay.get("/api/auth/me")).status_code == 401


async def test_logout_all_ends_every_session(clients: ClientFactory) -> None:
    first = clients()
    await setup_owner(first)
    second = clients()
    assert (await login(second, OWNER_EMAIL, OWNER_PASSWORD)).status_code == 200
    assert (await first.post("/api/auth/logout-all")).status_code == 204
    assert (await first.get("/api/auth/me")).status_code == 401
    assert (await second.get("/api/auth/me")).status_code == 401


async def test_list_and_revoke_own_sessions(clients: ClientFactory) -> None:
    laptop = clients()
    await setup_owner(laptop)
    phone = clients()
    phone.headers["User-Agent"] = "Phone Browser/1.0"
    assert (await login(phone, OWNER_EMAIL, OWNER_PASSWORD)).status_code == 200

    sessions = (await laptop.get("/api/auth/sessions")).json()
    assert len(sessions) == 2
    current = [s for s in sessions if s["current"]]
    other = [s for s in sessions if not s["current"]]
    assert len(current) == 1 and len(other) == 1
    assert other[0]["device"] == "Phone Browser/1.0"

    assert (await laptop.delete(f"/api/auth/sessions/{other[0]['id']}")).status_code == 204
    assert (await phone.get("/api/auth/me")).status_code == 401
    assert (await laptop.get("/api/auth/me")).status_code == 200

    # Revoking it again, or a random id, is "not found".
    missing = await laptop.delete(f"/api/auth/sessions/{other[0]['id']}")
    assert missing.status_code == 404


async def test_cannot_revoke_another_users_session(clients: ClientFactory) -> None:
    owner = clients()
    await setup_owner(owner)
    member = clients()
    await join(owner, member)
    owner_session = (await owner.get("/api/auth/sessions")).json()[0]["id"]
    response = await member.delete(f"/api/auth/sessions/{owner_session}")
    assert response.status_code == 404
    assert (await owner.get("/api/auth/me")).status_code == 200


async def test_users_get_separate_libraries(clients: ClientFactory) -> None:
    owner = clients()
    owner_me = await setup_owner(owner)
    member = clients()
    member_me = await join(owner, member)
    assert owner_me["libraryId"] and member_me["libraryId"]
    assert owner_me["libraryId"] != member_me["libraryId"]
    assert (await member.get("/api/auth/me")).json()["libraryId"] == member_me["libraryId"]


async def test_expired_session_is_rejected(app: FastAPI, api: httpx.AsyncClient) -> None:
    await setup_owner(api)
    await execute(app, update(AuthSession).values(expires_at=_now() - timedelta(seconds=1)))
    assert (await api.get("/api/auth/me")).status_code == 401


async def test_absolute_lifetime_is_enforced(app: FastAPI, api: httpx.AsyncClient) -> None:
    await setup_owner(api)
    await execute(
        app,
        update(AuthSession).values(
            created_at=_now() - timedelta(days=91), expires_at=_now() + timedelta(days=1)
        ),
    )
    assert (await api.get("/api/auth/me")).status_code == 401


async def test_use_slides_the_expiry(app: FastAPI, api: httpx.AsyncClient) -> None:
    await setup_owner(api)
    await execute(
        app,
        update(AuthSession).values(
            created_at=_now() - timedelta(days=10),
            last_used_at=_now() - timedelta(hours=1),
            expires_at=_now() + timedelta(hours=1),
        ),
    )
    assert (await api.get("/api/auth/me")).status_code == 200
    (row,) = await scalars(app, select(AuthSession))
    assert row.expires_at > _now() + timedelta(days=29)
    assert row.last_used_at > _now() - timedelta(minutes=1)


async def test_sliding_never_passes_the_absolute_limit(
    app: FastAPI, api: httpx.AsyncClient
) -> None:
    await setup_owner(api)
    created = _now() - timedelta(days=89)
    await execute(
        app,
        update(AuthSession).values(
            created_at=created,
            last_used_at=_now() - timedelta(hours=1),
            expires_at=_now() + timedelta(hours=1),
        ),
    )
    assert (await api.get("/api/auth/me")).status_code == 200
    (row,) = await scalars(app, select(AuthSession))
    assert row.expires_at <= created + timedelta(days=90)


# --- CSRF with a real session -----------------------------------------------------------------


async def test_cookie_alone_cannot_change_state(clients: ClientFactory) -> None:
    owner = clients()
    await setup_owner(owner)
    forged = _client_with_cookie(clients, session_cookie(owner), csrf=False)
    for method, path in (
        ("POST", "/api/auth/logout-all"),
        ("POST", "/api/users/invites"),
        ("POST", "/api/auth/password"),
    ):
        response = await forged.request(method, path, json={})
        assert response.status_code == 403
        assert error_code(response) == "csrf_failed"
    assert (await owner.get("/api/auth/me")).status_code == 200


# --- Password change --------------------------------------------------------------------------


async def test_password_change_flow(app: FastAPI, clients: ClientFactory) -> None:
    main = clients()
    await setup_owner(main)
    other = clients()
    assert (await login(other, OWNER_EMAIL, OWNER_PASSWORD)).status_code == 200

    wrong = await main.post(
        "/api/auth/password",
        json={"currentPassword": "not-it-not-it-1", "newPassword": "fresh-meadow-signal-55"},
    )
    assert wrong.status_code == 400
    assert error_code(wrong) == "invalid_current_password"

    weak = await main.post(
        "/api/auth/password",
        json={"currentPassword": OWNER_PASSWORD, "newPassword": "password1234"},
    )
    assert weak.status_code == 400
    assert error_code(weak) == "password_too_common"

    ok = await main.post(
        "/api/auth/password",
        json={"currentPassword": OWNER_PASSWORD, "newPassword": "fresh-meadow-signal-55"},
    )
    assert ok.status_code == 204
    assert (await main.get("/api/auth/me")).status_code == 200  # this session stays
    assert (await other.get("/api/auth/me")).status_code == 401  # others end
    assert (await login(clients(), OWNER_EMAIL, OWNER_PASSWORD)).status_code == 401
    assert (await login(clients(), OWNER_EMAIL, "fresh-meadow-signal-55")).status_code == 200
    actions = await audit_actions(app)
    assert "user.password_change" in actions
    assert "user.password_change.failure" in actions


async def test_password_change_attempts_are_rate_limited(clients: ClientFactory) -> None:
    main = clients()
    await setup_owner(main)
    body = {"currentPassword": "not-it-not-it-1", "newPassword": "fresh-meadow-signal-55"}
    for _ in range(6):
        assert (await main.post("/api/auth/password", json=body)).status_code == 400
    body["currentPassword"] = OWNER_PASSWORD
    assert (await main.post("/api/auth/password", json=body)).status_code == 429


# --- Audit hygiene ----------------------------------------------------------------------------


async def test_audit_log_holds_no_secrets(app: FastAPI, clients: ClientFactory) -> None:
    owner = clients()
    await setup_owner(owner)
    member = clients()
    await join(owner, member)
    await login(clients(), MEMBER_EMAIL, "wrong-password-0000")
    await login(clients(), MEMBER_EMAIL, MEMBER_PASSWORD)
    secrets = [OWNER_PASSWORD, MEMBER_PASSWORD, TEST_SETUP_TOKEN, session_cookie(owner)]
    rows = await scalars(app, select(AuditLog))
    assert rows
    for row in rows:
        blob = json.dumps(row.detail) + (row.target or "")
        for secret in secrets:
            assert secret not in blob
        assert "@" not in blob  # no email addresses either
