"""API tests for invites, reset links, roles and user management.

These need Postgres (see conftest); they skip locally without one and run in CI.
"""

import uuid
from datetime import UTC, datetime, timedelta

import anyio
import httpx
import pytest
from authkit import (
    MEMBER_EMAIL,
    MEMBER_PASSWORD,
    OWNER_EMAIL,
    OWNER_PASSWORD,
    ClientFactory,
    accept_invite,
    audit_actions,
    create_invite,
    error_code,
    execute,
    join,
    login,
    scalars,
    setup_owner,
)
from fastapi import FastAPI
from sqlalchemy import select, update

from openphotos.auth.tokens import hash_token
from openphotos.db.models import AuditLog, Invite, Library, User
from openphotos.db.models import Session as AuthSession

pytestmark = pytest.mark.anyio

NEW_PASSWORD = "quiet-ember-pocket-64"


def _now() -> datetime:
    return datetime.now(UTC)


@pytest.fixture
async def owner(clients: ClientFactory) -> httpx.AsyncClient:
    client = clients()
    await setup_owner(client)
    return client


async def _member(
    owner: httpx.AsyncClient, clients: ClientFactory
) -> tuple[httpx.AsyncClient, str]:
    client = clients()
    me = await join(owner, client)
    return client, me["id"]


# --- Invites ----------------------------------------------------------------------------------


async def test_invite_link_stores_only_a_hash(app: FastAPI, owner: httpx.AsyncClient) -> None:
    invite = await create_invite(owner)
    assert invite["purpose"] == "invite"
    assert invite["role"] == "member"
    assert invite["link"] == f"https://photos.example.test/invite#{invite['token']}"
    expires = datetime.fromisoformat(invite["expiresAt"])
    assert timedelta(days=6, hours=23) < expires - _now() <= timedelta(days=7)

    (row,) = await scalars(app, select(Invite))
    assert row.token_hash == hash_token(invite["token"])
    assert invite["token"] not in repr(row.__dict__)
    assert "invite.create" in await audit_actions(app)


async def test_inspect_then_accept_invite(
    app: FastAPI, owner: httpx.AsyncClient, clients: ClientFactory
) -> None:
    invite = await create_invite(owner)
    newcomer = clients()
    info = await newcomer.post("/api/auth/invites/inspect", json={"token": invite["token"]})
    assert info.status_code == 200
    assert info.json()["purpose"] == "invite"
    assert info.json()["role"] == "member"
    assert info.json()["email"] is None

    response = await accept_invite(newcomer, invite["token"])
    assert response.status_code == 201, response.text
    me = response.json()
    assert me["role"] == "member"
    assert me["email"] == MEMBER_EMAIL
    assert (await newcomer.get("/api/auth/me")).json()["id"] == me["id"]

    libraries = await scalars(app, select(Library).where(Library.owner_id == uuid.UUID(me["id"])))
    assert [str(lib.id) for lib in libraries] == [me["libraryId"]]
    (row,) = await scalars(app, select(Invite))
    assert row.used_at is not None and str(row.used_by) == me["id"]
    assert "invite.accept" in await audit_actions(app)


async def test_invite_is_single_use(owner: httpx.AsyncClient, clients: ClientFactory) -> None:
    invite = await create_invite(owner)
    assert (await accept_invite(clients(), invite["token"])).status_code == 201
    again = await accept_invite(clients(), invite["token"], email="second@example.test")
    assert again.status_code == 410
    assert error_code(again) == "link_used"


async def test_expired_invite_is_refused(
    app: FastAPI, owner: httpx.AsyncClient, clients: ClientFactory
) -> None:
    invite = await create_invite(owner)
    await execute(app, update(Invite).values(expires_at=_now() - timedelta(seconds=1)))
    response = await accept_invite(clients(), invite["token"])
    assert response.status_code == 410
    assert error_code(response) == "link_expired"
    assert len(await scalars(app, select(User))) == 1


async def test_unknown_invite_tokens_are_refused_and_rate_limited(
    owner: httpx.AsyncClient, clients: ClientFactory
) -> None:
    scanner = clients(ip="198.51.100.9")
    for i in range(11):
        response = await scanner.post(
            "/api/auth/invites/inspect", json={"token": f"made-up-token-{i:04d}-xxxxxxxx"}
        )
        assert response.status_code == 404
        assert error_code(response) == "link_invalid"
    invite = await create_invite(owner)
    blocked = await accept_invite(scanner, invite["token"])
    assert blocked.status_code == 429
    assert (await accept_invite(clients(), invite["token"])).status_code == 201


async def test_accept_needs_the_operator_acknowledgement(
    owner: httpx.AsyncClient, clients: ClientFactory
) -> None:
    invite = await create_invite(owner)
    response = await clients().post(
        "/api/auth/invites/accept",
        json={
            "token": invite["token"],
            "email": MEMBER_EMAIL,
            "displayName": "Maya",
            "password": MEMBER_PASSWORD,
            "acknowledgeOperatorAccess": False,
        },
    )
    assert response.status_code == 400
    assert error_code(response) == "acknowledgement_required"


async def test_accept_refuses_taken_email_and_weak_password(
    owner: httpx.AsyncClient, clients: ClientFactory
) -> None:
    invite = await create_invite(owner)
    taken = await accept_invite(clients(), invite["token"], email=OWNER_EMAIL.upper())
    assert taken.status_code == 409
    assert error_code(taken) == "email_taken"
    weak = await accept_invite(clients(), invite["token"], password="maya12345678")
    assert weak.status_code == 400
    # Neither attempt used up the invite.
    assert (await accept_invite(clients(), invite["token"])).status_code == 201


async def test_revoked_invite_cannot_be_used(
    owner: httpx.AsyncClient, clients: ClientFactory
) -> None:
    invite = await create_invite(owner)
    pending = (await owner.get("/api/users/invites")).json()
    assert [p["id"] for p in pending] == [invite["id"]]
    assert (await owner.delete(f"/api/users/invites/{invite['id']}")).status_code == 204
    assert (await owner.get("/api/users/invites")).json() == []
    response = await accept_invite(clients(), invite["token"])
    assert response.status_code == 404


async def test_owner_can_invite_an_admin(owner: httpx.AsyncClient, clients: ClientFactory) -> None:
    admin = clients()
    me = await join(owner, admin, role="admin", email="admin@example.test")
    assert me["role"] == "admin"


# --- Roles and authorization ------------------------------------------------------------------


async def test_member_cannot_use_admin_routes(
    owner: httpx.AsyncClient, clients: ClientFactory
) -> None:
    member, member_id = await _member(owner, clients)
    owner_id = (await owner.get("/api/auth/me")).json()["id"]
    attempts = [
        ("GET", "/api/users", None),
        ("GET", "/api/users/invites", None),
        ("POST", "/api/users/invites", {"role": "member"}),
        ("DELETE", "/api/users/invites/00000000-0000-7000-8000-000000000000", None),
        ("PUT", f"/api/users/{owner_id}/role", {"role": "member"}),
        ("PUT", f"/api/users/{member_id}/role", {"role": "owner"}),
        ("POST", f"/api/users/{owner_id}/disable", None),
        ("POST", f"/api/users/{owner_id}/enable", None),
        ("POST", f"/api/users/{owner_id}/reset-link", None),
    ]
    for method, path, body in attempts:
        response = await member.request(method, path, json=body)
        assert response.status_code == 403, (method, path, response.text)
        assert error_code(response) == "forbidden"
    assert (await member.get("/api/auth/me")).json()["role"] == "member"


async def test_admin_manages_member_invites_only(
    app: FastAPI, owner: httpx.AsyncClient, clients: ClientFactory
) -> None:
    admin = clients()
    await join(owner, admin, role="admin", email="admin@example.test")
    _, member_id = await _member(owner, clients)

    assert (await admin.get("/api/users")).status_code == 200
    invite = await create_invite(admin, "member")
    assert invite["role"] == "member"
    for role in ("admin", "owner"):
        response = await admin.post("/api/users/invites", json={"role": role})
        assert response.status_code == 403

    # Owner-only actions.
    for method, path, body in (
        ("PUT", f"/api/users/{member_id}/role", {"role": "admin"}),
        ("POST", f"/api/users/{member_id}/disable", None),
        ("POST", f"/api/users/{member_id}/reset-link", None),
    ):
        response = await admin.request(method, path, json=body)
        assert response.status_code == 403, (method, path)

    # Reset links and admin invites are invisible to admins and cannot be revoked by them.
    reset = (await owner.post(f"/api/users/{member_id}/reset-link")).json()
    admin_invite = await create_invite(owner, "admin")
    visible = {p["id"] for p in (await admin.get("/api/users/invites")).json()}
    assert invite["id"] in visible
    assert reset["id"] not in visible and admin_invite["id"] not in visible
    assert (await admin.delete(f"/api/users/invites/{reset['id']}")).status_code == 404
    assert (await admin.delete(f"/api/users/invites/{admin_invite['id']}")).status_code == 404
    assert (await admin.delete(f"/api/users/invites/{invite['id']}")).status_code == 204


async def test_admin_routes_need_a_recent_session(app: FastAPI, owner: httpx.AsyncClient) -> None:
    await execute(app, update(AuthSession).values(created_at=_now() - timedelta(hours=13)))
    response = await owner.get("/api/users")
    assert response.status_code == 403
    assert error_code(response) == "reauth_required"
    assert (await owner.get("/api/auth/me")).status_code == 200  # ordinary routes still work
    assert (await login(owner, OWNER_EMAIL, OWNER_PASSWORD)).status_code == 200
    assert (await owner.get("/api/users")).status_code == 200


async def test_owner_changes_roles(
    app: FastAPI, owner: httpx.AsyncClient, clients: ClientFactory
) -> None:
    member, member_id = await _member(owner, clients)
    response = await owner.put(f"/api/users/{member_id}/role", json={"role": "admin"})
    assert response.status_code == 200
    assert response.json()["role"] == "admin"
    assert (await member.get("/api/users")).status_code == 200  # effective immediately

    response = await owner.put(f"/api/users/{member_id}/role", json={"role": "member"})
    assert response.json()["role"] == "member"
    assert (await member.get("/api/users")).status_code == 403

    changes = [
        r.detail
        for r in await scalars(app, select(AuditLog).where(AuditLog.action == "user.role_change"))
    ]
    assert {(c["from_role"], c["to_role"]) for c in changes} == {
        ("member", "admin"),
        ("admin", "member"),
    }


async def test_owner_cannot_change_own_role_or_disable_self(owner: httpx.AsyncClient) -> None:
    owner_id = (await owner.get("/api/auth/me")).json()["id"]
    response = await owner.put(f"/api/users/{owner_id}/role", json={"role": "member"})
    assert response.status_code == 400
    assert error_code(response) == "cannot_change_self"
    assert (await owner.post(f"/api/users/{owner_id}/disable")).status_code == 400
    assert (await owner.post(f"/api/users/{owner_id}/reset-link")).status_code == 400


async def test_unknown_user_is_not_found(owner: httpx.AsyncClient) -> None:
    response = await owner.post("/api/users/00000000-0000-7000-8000-000000000000/disable")
    assert response.status_code == 404
    assert error_code(response) == "user_not_found"


async def test_role_values_are_validated(owner: httpx.AsyncClient, clients: ClientFactory) -> None:
    _, member_id = await _member(owner, clients)
    response = await owner.put(f"/api/users/{member_id}/role", json={"role": "superuser"})
    assert response.status_code == 422


# --- Disable and enable -----------------------------------------------------------------------


async def test_disabling_a_user_ends_their_sessions(
    app: FastAPI, owner: httpx.AsyncClient, clients: ClientFactory
) -> None:
    member, member_id = await _member(owner, clients)
    second = clients()
    assert (await login(second, MEMBER_EMAIL, MEMBER_PASSWORD)).status_code == 200

    response = await owner.post(f"/api/users/{member_id}/disable")
    assert response.status_code == 200
    assert response.json()["disabledAt"] is not None
    assert (await member.get("/api/auth/me")).status_code == 401
    assert (await second.get("/api/auth/me")).status_code == 401
    live = await scalars(
        app,
        select(AuthSession).where(
            AuthSession.user_id == uuid.UUID(member_id), AuthSession.revoked_at.is_(None)
        ),
    )
    assert live == []

    blocked = await login(clients(), MEMBER_EMAIL, MEMBER_PASSWORD)
    assert blocked.status_code == 403
    assert error_code(blocked) == "account_disabled"

    assert (await owner.post(f"/api/users/{member_id}/enable")).json()["disabledAt"] is None
    assert (await login(clients(), MEMBER_EMAIL, MEMBER_PASSWORD)).status_code == 200
    actions = await audit_actions(app)
    assert "user.disable" in actions and "user.enable" in actions


async def test_disabling_an_admin_voids_the_invites_they_created(
    owner: httpx.AsyncClient, clients: ClientFactory
) -> None:
    admin = clients()
    admin_me = await join(owner, admin, role="admin", email="admin@example.test")
    invite = await create_invite(admin, "member")
    assert (await owner.post(f"/api/users/{admin_me['id']}/disable")).status_code == 200
    response = await accept_invite(clients(), invite["token"])
    assert response.status_code == 404


async def test_demoting_an_admin_voids_the_invites_they_created(
    owner: httpx.AsyncClient, clients: ClientFactory
) -> None:
    admin = clients()
    admin_me = await join(owner, admin, role="admin", email="admin@example.test")
    invite = await create_invite(admin, "member")
    demoted = await owner.put(f"/api/users/{admin_me['id']}/role", json={"role": "member"})
    assert demoted.status_code == 200
    assert (await accept_invite(clients(), invite["token"])).status_code == 404


async def test_two_owners_demoting_each_other_leave_one_owner(
    app: FastAPI, owner: httpx.AsyncClient, clients: ClientFactory
) -> None:
    second = clients()
    second_me = await join(owner, second, role="owner", email="second@example.test")
    owner_id = (await owner.get("/api/auth/me")).json()["id"]
    statuses: list[int] = []

    async def demote(client: httpx.AsyncClient, target: str) -> None:
        response = await client.put(f"/api/users/{target}/role", json={"role": "member"})
        statuses.append(response.status_code)

    async with anyio.create_task_group() as tg:
        tg.start_soon(demote, owner, second_me["id"])
        tg.start_soon(demote, second, owner_id)

    assert sorted(statuses) == [200, 403]
    owners = await scalars(app, select(User).where(User.role == "owner"))
    assert len(owners) == 1


async def test_disabled_users_session_is_refused_even_if_not_revoked(
    app: FastAPI, owner: httpx.AsyncClient, clients: ClientFactory
) -> None:
    member, member_id = await _member(owner, clients)
    await execute(
        app, update(User).where(User.id == uuid.UUID(member_id)).values(disabled_at=_now())
    )
    assert (await member.get("/api/auth/me")).status_code == 401


# --- Owner-issued password reset --------------------------------------------------------------


async def test_reset_link_flow(
    app: FastAPI, owner: httpx.AsyncClient, clients: ClientFactory
) -> None:
    member, member_id = await _member(owner, clients)
    response = await owner.post(f"/api/users/{member_id}/reset-link")
    assert response.status_code == 201
    link = response.json()
    assert link["purpose"] == "reset"
    assert link["link"] == f"https://photos.example.test/reset#{link['token']}"
    assert (await member.get("/api/auth/me")).status_code == 200  # issuing signs nobody out

    holder = clients()
    info = (await holder.post("/api/auth/invites/inspect", json={"token": link["token"]})).json()
    assert info["purpose"] == "reset"
    assert info["email"] == MEMBER_EMAIL

    weak = await holder.post(
        "/api/auth/reset", json={"token": link["token"], "newPassword": "password1234"}
    )
    assert weak.status_code == 400

    done = await holder.post(
        "/api/auth/reset", json={"token": link["token"], "newPassword": NEW_PASSWORD}
    )
    assert done.status_code == 200, done.text
    assert done.json()["id"] == member_id
    assert (await holder.get("/api/auth/me")).status_code == 200
    assert (await member.get("/api/auth/me")).status_code == 401  # old sessions end
    assert (await login(clients(), MEMBER_EMAIL, MEMBER_PASSWORD)).status_code == 401
    assert (await login(clients(), MEMBER_EMAIL, NEW_PASSWORD)).status_code == 200

    reused = await clients().post(
        "/api/auth/reset", json={"token": link["token"], "newPassword": "another-fresh-pass-99"}
    )
    assert reused.status_code == 410
    actions = await audit_actions(app)
    assert "user.reset_link.create" in actions and "user.password_reset" in actions


async def test_new_reset_link_replaces_the_old_one(
    owner: httpx.AsyncClient, clients: ClientFactory
) -> None:
    _, member_id = await _member(owner, clients)
    first = (await owner.post(f"/api/users/{member_id}/reset-link")).json()
    second = (await owner.post(f"/api/users/{member_id}/reset-link")).json()
    old = await clients().post(
        "/api/auth/reset", json={"token": first["token"], "newPassword": NEW_PASSWORD}
    )
    assert old.status_code == 404
    new = await clients().post(
        "/api/auth/reset", json={"token": second["token"], "newPassword": NEW_PASSWORD}
    )
    assert new.status_code == 200


async def test_reset_and_invite_tokens_are_not_interchangeable(
    owner: httpx.AsyncClient, clients: ClientFactory
) -> None:
    _, member_id = await _member(owner, clients)
    reset = (await owner.post(f"/api/users/{member_id}/reset-link")).json()
    invite = await create_invite(owner)
    as_invite = await accept_invite(clients(), reset["token"], email="x@example.test")
    assert as_invite.status_code == 404
    as_reset = await clients().post(
        "/api/auth/reset", json={"token": invite["token"], "newPassword": NEW_PASSWORD}
    )
    assert as_reset.status_code == 404


async def test_expired_reset_link_is_refused(
    app: FastAPI, owner: httpx.AsyncClient, clients: ClientFactory
) -> None:
    _, member_id = await _member(owner, clients)
    link = (await owner.post(f"/api/users/{member_id}/reset-link")).json()
    await execute(
        app,
        update(Invite).where(Invite.purpose == "reset").values(expires_at=_now()),
    )
    response = await clients().post(
        "/api/auth/reset", json={"token": link["token"], "newPassword": NEW_PASSWORD}
    )
    assert response.status_code == 410
    assert error_code(response) == "link_expired"


async def test_disabled_users_cannot_be_reset(
    owner: httpx.AsyncClient, clients: ClientFactory
) -> None:
    _, member_id = await _member(owner, clients)
    link = (await owner.post(f"/api/users/{member_id}/reset-link")).json()
    assert (await owner.post(f"/api/users/{member_id}/disable")).status_code == 200
    # Disabling voided the pending link, and no new one can be issued.
    used = await clients().post(
        "/api/auth/reset", json={"token": link["token"], "newPassword": NEW_PASSWORD}
    )
    assert used.status_code == 404
    response = await owner.post(f"/api/users/{member_id}/reset-link")
    assert response.status_code == 409
    assert error_code(response) == "user_disabled"
