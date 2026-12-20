"""Unit tests for the accounts building blocks. None of these need a database."""

import hashlib
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr, ValidationError
from starlette.responses import Response

from openphotos.api.main import create_app
from openphotos.auth import passwords, throttle
from openphotos.auth.audit import _check_detail
from openphotos.auth.cookies import (
    INSECURE_NAME,
    SECURE_NAME,
    clear_session_cookie,
    cookie_name,
    set_session_cookie,
)
from openphotos.auth.csrf import CSRF_HEADER
from openphotos.auth.passwords import PasswordPolicyError, check_policy
from openphotos.auth.tokens import (
    fingerprint,
    hash_token,
    new_token,
    plausible_token,
    tokens_equal,
)
from openphotos.config import Settings

# --- Password hashing -------------------------------------------------------------------------


def test_hash_is_argon2id_with_configured_parameters() -> None:
    hashed = passwords.hash_password_sync("lantern-orchard-copper-91")
    assert hashed.startswith("$argon2id$v=19$")
    assert (
        f"m={passwords.ARGON2_MEMORY_KIB},t={passwords.ARGON2_TIME_COST},"
        f"p={passwords.ARGON2_PARALLELISM}"
    ) in hashed
    assert "lantern" not in hashed


def test_hash_is_salted() -> None:
    assert passwords.hash_password_sync("same password here") != passwords.hash_password_sync(
        "same password here"
    )


def test_verify_accepts_right_and_rejects_wrong_password() -> None:
    hashed = passwords.hash_password_sync("lantern-orchard-copper-91")
    assert passwords.verify_password_sync(hashed, "lantern-orchard-copper-91")
    assert not passwords.verify_password_sync(hashed, "lantern-orchard-copper-92")
    assert not passwords.verify_password_sync(hashed, "")


def test_verify_rejects_garbage_hash_without_raising() -> None:
    assert not passwords.verify_password_sync("not-a-hash", "whatever")
    assert passwords.needs_rehash("not-a-hash")


def test_passwords_are_nfkc_normalized() -> None:
    # U+FB01 (the "fi" ligature) normalizes to "fi" under NFKC.
    hashed = passwords.hash_password_sync("ﬁne-grained-salt-42")
    assert passwords.verify_password_sync(hashed, "fine-grained-salt-42")


def test_weaker_parameters_need_rehash() -> None:
    from argon2 import PasswordHasher

    weak = PasswordHasher(time_cost=1, memory_cost=8192, parallelism=1).hash("x" * 12)
    assert passwords.needs_rehash(weak)
    assert not passwords.needs_rehash(passwords.hash_password_sync("x" * 12))


@pytest.mark.anyio
async def test_async_verify_spends_a_verification_for_unknown_accounts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []
    original = passwords.verify_password_sync

    def counting(stored_hash: str, password: str) -> bool:
        calls.append(stored_hash)
        return original(stored_hash, password)

    monkeypatch.setattr(passwords, "verify_password_sync", counting)
    assert await passwords.verify_password(None, "anything at all") is False
    assert len(calls) == 1
    assert calls[0].startswith("$argon2id$")  # a real hash with the real parameters


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


# --- Password policy --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "password",
    [
        "lantern-orchard-copper-91",
        "harbour violet tandem",
        "correct-kayak-lantern-77",
        "Zq8!vR2#mL5@",
        "élan vital brûlé crème",
    ],
)
def test_policy_accepts_reasonable_passwords(password: str) -> None:
    check_policy(password, email="maya@example.test", display_name="Maya")


@pytest.mark.parametrize(
    ("password", "code"),
    [
        ("short-pw-1", "password_too_short"),
        ("x" * 1025, "password_too_long"),
        ("password1234", "password_too_common"),
        ("Password1234!", "password_too_common"),
        ("P A S S W O R D 2026", "password_too_common"),
        ("dragondragon99", "password_too_common"),
        ("123456789012", "password_too_common"),
        ("qwertyuiop12", "password_too_common"),
        ("abcdefghijklmnop", "password_too_common"),
        ("zyxwvutsrqpo", "password_too_common"),
        ("aaaaaaaaaaaa", "password_too_common"),
        ("abcabcabcabc", "password_too_common"),
        ("1q2w3e4r5t6y", "password_too_common"),
        ("openphotos2026!", "password_too_common"),
        ("mayasmith-2026", "password_too_common"),
        ("Maya Smith 1990", "password_too_common"),
    ],
)
def test_policy_rejects(password: str, code: str) -> None:
    with pytest.raises(PasswordPolicyError) as info:
        check_policy(password, email="maya.smith@example.test", display_name="Maya Smith")
    assert info.value.code == code


def test_policy_counts_characters_not_bytes() -> None:
    check_policy("ありがとうございます日本", email="", display_name="")  # 12 characters
    with pytest.raises(PasswordPolicyError):
        check_policy("ありがとうございます日", email="", display_name="")  # 11


# --- Tokens -----------------------------------------------------------------------------------


def test_tokens_are_256_bit_and_unique() -> None:
    tokens = {new_token() for _ in range(200)}
    assert len(tokens) == 200
    for token in tokens:
        assert len(token) == 43  # 32 bytes of URL-safe base64, unpadded
        assert plausible_token(token)


def test_hash_token_is_sha256() -> None:
    assert hash_token("abc") == hashlib.sha256(b"abc").digest()
    assert len(hash_token(new_token())) == 32


def test_plausible_token_bounds_input() -> None:
    assert not plausible_token("")
    assert not plausible_token("short")
    assert not plausible_token("a" * 129)
    assert not plausible_token("é" * 20)


def test_tokens_equal() -> None:
    assert tokens_equal("setup-token-value-123", "setup-token-value-123")
    assert not tokens_equal("setup-token-value-123", "setup-token-value-124")
    assert not tokens_equal("setup-token-value-123", "")


def test_fingerprint_is_not_the_value() -> None:
    assert "maya" not in fingerprint("maya@example.test")
    assert fingerprint("a") == fingerprint("a") != fingerprint("b")


# --- Cookies ----------------------------------------------------------------------------------


def _set_cookie_header(settings: Settings) -> str:
    response = Response()
    set_session_cookie(response, settings, "tok", max_age=3600)
    return response.headers["set-cookie"]


def test_secure_cookie_has_host_prefix_and_flags() -> None:
    header = _set_cookie_header(Settings(cookie_secure=True))
    assert header.startswith(f"{SECURE_NAME}=tok;")
    lowered = header.lower()
    for flag in ("httponly", "secure", "samesite=lax", "path=/", "max-age=3600"):
        assert flag in lowered
    assert "domain" not in lowered


def test_insecure_cookie_for_http_development() -> None:
    header = _set_cookie_header(Settings(cookie_secure=False))
    assert header.startswith(f"{INSECURE_NAME}=tok;")
    lowered = header.lower()
    assert "secure" not in lowered
    assert "httponly" in lowered
    assert "samesite=lax" in lowered


def test_clear_cookie_expires_it() -> None:
    response = Response()
    clear_session_cookie(response, Settings())
    header = response.headers["set-cookie"].lower()
    assert header.startswith(SECURE_NAME.lower())
    assert "max-age=0" in header


def test_cookie_name_depends_on_mode() -> None:
    assert cookie_name(Settings(cookie_secure=True)) == SECURE_NAME
    assert cookie_name(Settings(cookie_secure=False)) == INSECURE_NAME


# --- Throttle policy --------------------------------------------------------------------------


def test_lock_starts_after_free_failures_and_doubles_up_to_the_cap() -> None:
    policy = throttle.Policy("t", free_failures=5)
    assert [policy.lock_for(n) for n in range(6)] == [None] * 6
    assert policy.lock_for(6) == timedelta(seconds=30)
    assert policy.lock_for(7) == timedelta(seconds=60)
    assert policy.lock_for(8) == timedelta(seconds=120)
    assert policy.lock_for(12) == timedelta(minutes=15)
    assert policy.lock_for(10_000) == timedelta(minutes=15)


def test_throttle_keys_do_not_contain_raw_values() -> None:
    key = throttle.LOGIN_ACCOUNT.key("maya@example.test")
    assert key.startswith("login-account:")
    assert "maya" not in key


# --- Audit ------------------------------------------------------------------------------------


@pytest.mark.parametrize("key", ["password", "new_password", "token", "token_hash", "email"])
def test_audit_detail_refuses_secret_looking_keys(key: str) -> None:
    with pytest.raises(ValueError, match="audit detail"):
        _check_detail({key: "x"})


def test_audit_detail_allows_ordinary_keys() -> None:
    _check_detail({"ip": "203.0.113.1", "reason": "invalid_credentials", "role": "member"})


# --- Settings ---------------------------------------------------------------------------------


def test_setup_token_must_be_long() -> None:
    with pytest.raises(ValidationError):
        Settings(setup_token=SecretStr("short"))
    assert Settings(setup_token=SecretStr("x" * 16)).setup_token is not None


def test_public_url_is_normalized() -> None:
    assert Settings(public_url="https://photos.example.test/").public_url == (
        "https://photos.example.test"
    )
    assert Settings(public_url="").public_url is None
    with pytest.raises(ValidationError):
        Settings(public_url="photos.example.test")


def test_insecure_cookies_are_refused_in_production() -> None:
    with pytest.raises(RuntimeError, match="COOKIE_SECURE"):
        create_app(Settings(environment="production", cookie_secure=False, log_format="console"))


# --- CSRF (rejected before any database access) -----------------------------------------------


@pytest.fixture
def plain_client() -> TestClient:
    return TestClient(create_app(Settings(log_format="console")), base_url="https://testserver")


def test_unsafe_request_without_csrf_header_is_refused(plain_client: TestClient) -> None:
    response = plain_client.post("/api/auth/login", json={"email": "a@b.c", "password": "x"})
    assert response.status_code == 403
    assert response.json()["detail"]["code"] == "csrf_failed"
    assert response.headers["cache-control"] == "no-store"


@pytest.mark.parametrize("method", ["POST", "PUT", "PATCH", "DELETE"])
def test_every_unsafe_method_needs_the_header(plain_client: TestClient, method: str) -> None:
    response = plain_client.request(method, "/api/users/invites/123")
    assert response.status_code == 403
    assert response.json()["detail"]["code"] == "csrf_failed"


def test_unsafe_requests_outside_api_are_checked_too(plain_client: TestClient) -> None:
    response = plain_client.post("/not-api")
    assert response.status_code == 403
    assert response.json()["detail"]["code"] == "csrf_failed"


def test_wrong_csrf_header_value_is_refused(plain_client: TestClient) -> None:
    response = plain_client.post("/api/auth/logout", headers={CSRF_HEADER: "yes"})
    assert response.status_code == 403


@pytest.mark.parametrize("site", ["cross-site", "same-site"])
def test_cross_site_fetch_is_refused_even_with_header(plain_client: TestClient, site: str) -> None:
    response = plain_client.post(
        "/api/auth/logout", headers={CSRF_HEADER: "1", "Sec-Fetch-Site": site}
    )
    assert response.status_code == 403
    assert response.json()["detail"]["code"] == "csrf_failed"


def test_same_origin_request_with_header_passes_the_middleware(plain_client: TestClient) -> None:
    # Logout without a cookie touches no database and answers 204.
    response = plain_client.post(
        "/api/auth/logout", headers={CSRF_HEADER: "1", "Sec-Fetch-Site": "same-origin"}
    )
    assert response.status_code == 204
    assert "max-age=0" in response.headers["set-cookie"].lower()


def test_safe_methods_do_not_need_the_header(plain_client: TestClient) -> None:
    assert plain_client.get("/api/health").status_code == 200
    # No cookie: 401 from the session check, not 403 from CSRF.
    response = plain_client.get("/api/auth/me")
    assert response.status_code == 401
    assert response.json()["detail"]["code"] == "unauthenticated"


def test_garbage_session_cookie_is_unauthenticated(plain_client: TestClient) -> None:
    # Fails the token shape check before any database access.
    response = plain_client.get("/api/auth/me", headers={"Cookie": f"{SECURE_NAME}=x"})
    assert response.status_code == 401


def test_openapi_documents_the_auth_and_user_routes(plain_client: TestClient) -> None:
    spec = plain_client.get("/api/openapi.json").json()
    for path in (
        "/api/auth/setup",
        "/api/auth/login",
        "/api/auth/logout",
        "/api/auth/logout-all",
        "/api/auth/me",
        "/api/auth/sessions",
        "/api/auth/sessions/{session_id}",
        "/api/auth/password",
        "/api/auth/invites/inspect",
        "/api/auth/invites/accept",
        "/api/auth/reset",
        "/api/users",
        "/api/users/invites",
        "/api/users/invites/{invite_id}",
        "/api/users/{user_id}/role",
        "/api/users/{user_id}/disable",
        "/api/users/{user_id}/enable",
        "/api/users/{user_id}/reset-link",
    ):
        assert path in spec["paths"], path
    me = spec["components"]["schemas"]["Me"]["properties"]
    assert {"displayName", "libraryId", "createdAt"} <= set(me)
    assert "ErrorResponse" in spec["components"]["schemas"]
