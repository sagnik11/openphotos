"""Unit tests for session cookie validation, CSRF and settings. None of these need a database."""

import base64
import hashlib
import hmac

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr, ValidationError

from openphotos.api.main import create_app
from openphotos.auth.audit import _check_detail
from openphotos.auth.csrf import CSRF_HEADER
from openphotos.auth.session import (
    INSECURE_COOKIE_NAME,
    SECURE_COOKIE_NAME,
    cookie_name,
    sign,
    unsign,
)
from openphotos.config import Settings

# Shared with auth/test/cookie-contract.test.ts, which checks it against Better Auth's own
# signing code (better-call serializeSignedCookie). Change both together.
CONTRACT_SECRET = "openphotos-contract-test-secret-0123456789"
CONTRACT_TOKEN = "AbCdEfGhIjKlMnOpQrStUvWxYz012345"
CONTRACT_COOKIE = (
    "AbCdEfGhIjKlMnOpQrStUvWxYz012345.IAbkPQQlZl21ZdSxk%2FouJKy6T%2FH9IcHPPUt9fb1IJ%2F4%3D"
)
TEST_SECRET = "s" * 40

# --- Cookie signature -------------------------------------------------------------------------


def test_contract_vector_matches_better_auth() -> None:
    assert sign(CONTRACT_TOKEN, CONTRACT_SECRET) == CONTRACT_COOKIE
    assert unsign(CONTRACT_COOKIE, CONTRACT_SECRET) == CONTRACT_TOKEN


def test_unsign_accepts_the_decoded_form() -> None:
    # Some cookie parsers hand over the value already percent-decoded.
    decoded = "AbCdEfGhIjKlMnOpQrStUvWxYz012345.IAbkPQQlZl21ZdSxk/ouJKy6T/H9IcHPPUt9fb1IJ/4="
    assert unsign(decoded, CONTRACT_SECRET) == CONTRACT_TOKEN


def test_unsign_refuses_another_secret() -> None:
    assert unsign(CONTRACT_COOKIE, CONTRACT_SECRET + "x") is None


def test_unsign_refuses_a_changed_token() -> None:
    tampered = "B" + CONTRACT_COOKIE[1:]
    assert unsign(tampered, CONTRACT_SECRET) is None


def test_unsign_refuses_a_changed_signature() -> None:
    tampered = CONTRACT_COOKIE.replace("IAbk", "IAbj")
    assert unsign(tampered, CONTRACT_SECRET) is None


@pytest.mark.parametrize(
    "value",
    [
        "",
        CONTRACT_TOKEN,  # unsigned token, as stored in the database
        f"{CONTRACT_TOKEN}.",
        f".{CONTRACT_TOKEN}",
        f"{CONTRACT_TOKEN}.not-base64-at-all-but-44-characters-long-xx=",
        f"{CONTRACT_TOKEN}.{'A' * 43}=" + "A",  # wrong length
        "%E0%A4%A",  # broken percent-encoding
        "x" * 300 + ".abc",
    ],
)
def test_unsign_refuses_garbage(value: str) -> None:
    assert unsign(value, CONTRACT_SECRET) is None


def test_unsign_refuses_non_ascii_tokens() -> None:
    token = "tök" + "x" * 30
    digest = hmac.new(CONTRACT_SECRET.encode(), token.encode(), hashlib.sha256).digest()
    value = f"{token}.{base64.b64encode(digest).decode()}"
    assert unsign(value, CONTRACT_SECRET) is None


def test_token_may_contain_dots() -> None:
    # The signature is split at the last dot, as better-call does.
    token = "abc.def." + "x" * 24
    assert unsign(sign(token, CONTRACT_SECRET), CONTRACT_SECRET) == token


def test_cookie_name_depends_on_mode() -> None:
    assert cookie_name(True) == SECURE_COOKIE_NAME == "__Host-openphotos.session_token"
    assert cookie_name(False) == INSECURE_COOKIE_NAME == "openphotos.session_token"


# --- Audit ------------------------------------------------------------------------------------


@pytest.mark.parametrize("key", ["password", "new_password", "token", "token_hash", "email"])
def test_audit_detail_refuses_secret_looking_keys(key: str) -> None:
    with pytest.raises(ValueError, match="audit detail"):
        _check_detail({key: "x"})


def test_audit_detail_allows_ordinary_keys() -> None:
    _check_detail({"ip": "203.0.113.1", "reason": "invalid_credentials", "role": "member"})


# --- Settings ---------------------------------------------------------------------------------


def test_auth_secret_must_be_long() -> None:
    with pytest.raises(ValidationError):
        Settings(auth_secret=SecretStr("short"))
    assert Settings(auth_secret=SecretStr("x" * 32)).auth_secret is not None


def test_auth_secret_is_read_from_better_auth_secret(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BETTER_AUTH_SECRET", TEST_SECRET)
    secret = Settings().auth_secret
    assert secret is not None
    assert secret.get_secret_value() == TEST_SECRET


def test_insecure_cookies_are_refused_in_production() -> None:
    with pytest.raises(RuntimeError, match="COOKIE_SECURE"):
        create_app(
            Settings(
                environment="production",
                cookie_secure=False,
                auth_secret=SecretStr(TEST_SECRET),
                log_format="console",
            )
        )


def test_production_needs_the_auth_secret(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("BETTER_AUTH_SECRET", raising=False)
    with pytest.raises(RuntimeError, match="BETTER_AUTH_SECRET"):
        create_app(Settings(environment="production", log_format="console"))


# --- CSRF and unauthenticated requests (no database access) -----------------------------------


@pytest.fixture
def plain_client() -> TestClient:
    settings = Settings(log_format="console", auth_secret=SecretStr(TEST_SECRET))
    return TestClient(create_app(settings), base_url="https://testserver")


def test_unsafe_request_without_csrf_header_is_refused(plain_client: TestClient) -> None:
    response = plain_client.post("/api/me", json={})
    assert response.status_code == 403
    assert response.json()["detail"]["code"] == "csrf_failed"
    assert response.headers["cache-control"] == "no-store"


@pytest.mark.parametrize("method", ["POST", "PUT", "PATCH", "DELETE"])
def test_every_unsafe_method_needs_the_header(plain_client: TestClient, method: str) -> None:
    response = plain_client.request(method, "/api/admin/audit-log")
    assert response.status_code == 403
    assert response.json()["detail"]["code"] == "csrf_failed"


def test_unsafe_requests_outside_api_are_checked_too(plain_client: TestClient) -> None:
    response = plain_client.post("/not-api")
    assert response.status_code == 403
    assert response.json()["detail"]["code"] == "csrf_failed"


def test_wrong_csrf_header_value_is_refused(plain_client: TestClient) -> None:
    response = plain_client.post("/api/me", headers={CSRF_HEADER: "yes"})
    assert response.status_code == 403


@pytest.mark.parametrize("site", ["cross-site", "same-site"])
def test_cross_site_fetch_is_refused_even_with_header(plain_client: TestClient, site: str) -> None:
    response = plain_client.post("/api/me", headers={CSRF_HEADER: "1", "Sec-Fetch-Site": site})
    assert response.status_code == 403
    assert response.json()["detail"]["code"] == "csrf_failed"


def test_same_origin_request_with_header_passes_the_middleware(plain_client: TestClient) -> None:
    response = plain_client.post(
        "/api/me", headers={CSRF_HEADER: "1", "Sec-Fetch-Site": "same-origin"}
    )
    # Past the middleware: the route only allows GET.
    assert response.status_code == 405


def test_safe_methods_do_not_need_the_header(plain_client: TestClient) -> None:
    assert plain_client.get("/api/health").status_code == 200
    # No cookie: 401 from the session check, not 403 from CSRF.
    response = plain_client.get("/api/me")
    assert response.status_code == 401
    assert response.json()["detail"]["code"] == "unauthenticated"


@pytest.mark.parametrize(
    "value",
    [
        "x",
        CONTRACT_TOKEN,  # a raw token without signature
        sign(CONTRACT_TOKEN, "another-secret-of-at-least-32-characters!"),
    ],
)
def test_bad_session_cookie_is_refused_before_the_database(
    plain_client: TestClient, value: str
) -> None:
    # The settings point at no reachable database: getting 401 proves no query was made.
    response = plain_client.get("/api/me", headers={"Cookie": f"{SECURE_COOKIE_NAME}={value}"})
    assert response.status_code == 401
    assert response.json()["detail"]["code"] == "unauthenticated"


def test_insecure_cookie_name_is_ignored_in_secure_mode(plain_client: TestClient) -> None:
    value = sign(CONTRACT_TOKEN, TEST_SECRET)
    response = plain_client.get("/api/me", headers={"Cookie": f"{INSECURE_COOKIE_NAME}={value}"})
    assert response.status_code == 401


def test_without_a_secret_every_cookie_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("BETTER_AUTH_SECRET", raising=False)
    client = TestClient(create_app(Settings(log_format="console")), base_url="https://testserver")
    value = sign(CONTRACT_TOKEN, TEST_SECRET)
    response = client.get("/api/me", headers={"Cookie": f"{SECURE_COOKIE_NAME}={value}"})
    assert response.status_code == 401


def test_openapi_documents_the_routes(plain_client: TestClient) -> None:
    spec = plain_client.get("/api/openapi.json").json()
    assert {"/api/health", "/api/me", "/api/admin/audit-log"} <= set(spec["paths"])
    assert not any(path.startswith("/api/auth") for path in spec["paths"])
