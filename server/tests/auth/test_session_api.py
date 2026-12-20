"""Session validation against Postgres: what FastAPI accepts and refuses."""

from datetime import UTC, datetime, timedelta

import httpx
import pytest
from sessionkit import SECRET, Seeder, cookie

from openphotos.auth.session import INSECURE_COOKIE_NAME, sign

pytestmark = pytest.mark.anyio


async def test_valid_session_reaches_me(api: httpx.AsyncClient, seed: Seeder) -> None:
    owner = seed.user("owner")
    response = await api.get("/api/me", headers=cookie(seed.session(owner)))
    assert response.status_code == 200
    body = response.json()
    assert body["id"] == str(owner)
    assert body["role"] == "owner"
    assert body["libraryId"] is not None
    assert set(body) == {"id", "email", "displayName", "role", "libraryId", "createdAt"}


async def test_tampered_cookie_is_refused(api: httpx.AsyncClient, seed: Seeder) -> None:
    value = seed.session(seed.user())
    token, _, signature = value.rpartition(".")
    tampered = f"{token[:-1]}{'A' if token[-1] != 'A' else 'B'}.{signature}"
    assert (await api.get("/api/me", headers=cookie(tampered))).status_code == 401


async def test_unknown_token_with_valid_signature_is_refused(api: httpx.AsyncClient) -> None:
    value = sign("x" * 32, SECRET)
    assert (await api.get("/api/me", headers=cookie(value))).status_code == 401


async def test_expired_session_is_refused(api: httpx.AsyncClient, seed: Seeder) -> None:
    value = seed.session(seed.user(), expires_in=timedelta(seconds=-1))
    response = await api.get("/api/me", headers=cookie(value))
    assert response.status_code == 401
    assert response.json()["detail"]["code"] == "unauthenticated"


async def test_session_past_its_absolute_lifetime_is_refused(
    api: httpx.AsyncClient, seed: Seeder
) -> None:
    # Still within its sliding expiry, but created more than session_max_days (90) ago.
    value = seed.session(seed.user(), age=timedelta(days=91))
    assert (await api.get("/api/me", headers=cookie(value))).status_code == 401


async def test_deleted_session_is_refused(api: httpx.AsyncClient, seed: Seeder) -> None:
    user = seed.user()
    value = seed.session(user)
    assert (await api.get("/api/me", headers=cookie(value))).status_code == 200
    seed.execute("DELETE FROM sessions WHERE user_id = :user", user=user)
    assert (await api.get("/api/me", headers=cookie(value))).status_code == 401


async def test_disabled_user_is_refused(api: httpx.AsyncClient, seed: Seeder) -> None:
    seed.user("owner")  # keeps an active owner, so the member can be banned
    member = seed.user("member")
    value = seed.session(member)
    seed.execute("UPDATE users SET banned = true WHERE id = :id", id=member)
    response = await api.get("/api/me", headers=cookie(value))
    assert response.status_code == 401


async def test_ban_that_has_expired_no_longer_applies(api: httpx.AsyncClient, seed: Seeder) -> None:
    member = seed.user("member", banned=True, ban_expires=datetime.now(UTC) - timedelta(hours=1))
    assert (await api.get("/api/me", headers=cookie(seed.session(member)))).status_code == 200


async def test_impersonated_session_is_refused(api: httpx.AsyncClient, seed: Seeder) -> None:
    owner = seed.user("owner")
    member = seed.user("member")
    value = seed.session(member, impersonated_by=owner)
    assert (await api.get("/api/me", headers=cookie(value))).status_code == 401


async def test_insecure_cookie_name_is_not_read_in_secure_mode(
    api: httpx.AsyncClient, seed: Seeder
) -> None:
    value = seed.session(seed.user())
    response = await api.get("/api/me", headers={"Cookie": f"{INSECURE_COOKIE_NAME}={value}"})
    assert response.status_code == 401


async def test_member_on_owner_route_is_forbidden(api: httpx.AsyncClient, seed: Seeder) -> None:
    seed.user("owner")
    member = seed.user("member")
    response = await api.get("/api/admin/audit-log", headers=cookie(seed.session(member)))
    assert response.status_code == 403
    assert response.json()["detail"]["code"] == "forbidden"


async def test_admin_on_owner_route_is_forbidden(api: httpx.AsyncClient, seed: Seeder) -> None:
    seed.user("owner")
    admin = seed.user("admin")
    response = await api.get("/api/admin/audit-log", headers=cookie(seed.session(admin)))
    assert response.status_code == 403


async def test_owner_reads_the_audit_log(api: httpx.AsyncClient, seed: Seeder) -> None:
    owner = seed.user("owner")
    seed.execute(
        "INSERT INTO audit_log (id, action, actor_id, target, detail) "
        "VALUES (gen_random_uuid(), 'auth.login.success', :actor, :target, "
        '\'{"method": "password"}\')',
        actor=owner,
        target=str(owner),
    )
    response = await api.get("/api/admin/audit-log", headers=cookie(seed.session(owner)))
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    [entry] = response.json()
    assert entry["action"] == "auth.login.success"
    assert entry["actorId"] == str(owner)
    assert entry["detail"] == {"method": "password"}


async def test_owner_route_needs_a_recent_sign_in(api: httpx.AsyncClient, seed: Seeder) -> None:
    owner = seed.user("owner")
    value = seed.session(owner, age=timedelta(hours=13))
    response = await api.get("/api/admin/audit-log", headers=cookie(value))
    assert response.status_code == 403
    assert response.json()["detail"]["code"] == "reauth_required"
    # Ordinary routes still accept the older session.
    assert (await api.get("/api/me", headers=cookie(value))).status_code == 200
