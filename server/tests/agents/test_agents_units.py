"""Connected apps without a database: tokens, the messages of MCP, the list of tools, the documents
for the sign-in, and what the door refuses before it asks anybody. The rest is in
``tests/sharing/test_connected_apps.py``."""

import json
import logging
import pathlib
import re
import uuid
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi import FastAPI

from agentkit import APP, KEY, KEY_ID, LEGACY, MODERN, PUBLIC_URL, Mcp, b64, jwk, no_cookies, token
from openphotos.agents import connections, protocol, registry, tokens
from openphotos.agents.protocol import Server, UnknownTool
from openphotos.api.main import create_app
from openphotos.config import Settings
from openphotos.db.models import User
from openphotos.logging import hide_secret_paths

pytestmark = pytest.mark.anyio

USER = uuid.UUID("01890000-0000-7000-8000-00000000000a")


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


def make_app(**settings: Any) -> FastAPI:
    return create_app(
        Settings(
            **{
                "log_format": "console",
                "public_url": PUBLIC_URL,
                # Nobody listens there: a test that gets as far as the database fails.
                "database_url": "postgresql+psycopg://nobody@127.0.0.1:1/none?connect_timeout=1",
                **settings,
            }
        )
    )


# --- Tokens -----------------------------------------------------------------------------------


def read(value: str) -> tokens.Claims:
    return tokens.read(value, PUBLIC_URL, datetime.now(UTC))


def test_a_token_of_the_auth_service_is_understood() -> None:
    claims = read(token(USER))
    assert (claims.user_id, claims.key_id, claims.client_id) == (USER, KEY_ID, APP)
    assert claims.scopes == {"photos.read", "offline_access"}
    tokens.verify(claims, tokens.public_key(jwk()))


@pytest.mark.parametrize(
    "bad",
    [
        pytest.param({"aud": f"{PUBLIC_URL}/api"}, id="for something else here"),
        pytest.param({"aud": "https://other.example.test/mcp"}, id="for another server"),
        pytest.param({"aud": [f"{PUBLIC_URL}/mcp", "https://x.test"]}, id="for others too"),
        pytest.param({"aud": None}, id="for nobody"),
        pytest.param({"iss": "https://evil.example.test/api/auth"}, id="by another server"),
        pytest.param({"iss": None}, id="by nobody"),
        pytest.param({"exp": None}, id="for ever"),
        pytest.param({"exp": True}, id="a time that is none"),
        pytest.param({"exp": 1e400}, id="a time without end"),
        pytest.param({"iat": None}, id="made at no time"),
        pytest.param({"valid": timedelta(days=2)}, id="for too long"),
        pytest.param({"valid": timedelta(seconds=-1)}, id="expired"),
        pytest.param({"issued": datetime.now(UTC) + timedelta(hours=1)}, id="of the future"),
        pytest.param({"sub": "alice"}, id="a user that is no id"),
        pytest.param({"scope": ["photos.read"]}, id="permissions as a list"),
        pytest.param({"client_id": ""}, id="no app"),
        pytest.param({"header": {"alg": "none"}}, id="not signed"),
        pytest.param({"header": {"alg": "HS256"}}, id="signed with a password"),
        pytest.param({"header": {"typ": "JWT"}}, id="an id token"),
        pytest.param({"header": {"kid": "../../key"}}, id="a key that is no id"),
        pytest.param({"header": {"crit": ["exp"]}}, id="with conditions"),
    ],
)
def test_any_other_token_is_refused_before_a_key_is_looked_up(bad: dict[str, Any]) -> None:
    with pytest.raises(tokens.BadToken):
        read(token(USER, **bad))


@pytest.mark.parametrize("junk", ["", ".", "..", "a.b.c", "é.é.é", "x" * 5000, "W10.W10.W10"])
def test_what_is_no_token_is_refused(junk: str) -> None:
    with pytest.raises(tokens.BadToken):
        read(junk)


def test_a_changed_or_forged_token_does_not_verify() -> None:
    key = tokens.public_key(jwk())
    header, body, signature = token(USER).split(".")
    other = token(uuid.uuid4()).split(".")[1]
    forged = token(USER, key=Ed25519PrivateKey.generate())
    for bad in (f"{header}.{other}.{signature}", forged, f"{header}.{body}.{b64(bytes(64))}"):
        with pytest.raises(tokens.BadToken):
            tokens.verify(read(bad), key)


@pytest.mark.parametrize(
    "stored",
    [
        "",
        "[]",
        '{"kty":"RSA"}',
        '{"kty":"OKP","crv":"Ed25519"}',
        '{"kty":"OKP","crv":"Ed25519","x":"AA"}',
    ],
)
def test_a_key_of_another_kind_is_not_used(stored: str) -> None:
    with pytest.raises(tokens.BadToken):
        tokens.public_key(stored)


def test_only_a_few_keys_are_kept() -> None:
    keys, ids = connections.KeyCache(), [uuid.uuid4() for _ in range(20)]
    for one in ids:
        keys.put(one, KEY.public_key())
    assert keys.get(ids[0]) is None
    assert sum(keys.get(i) is not None for i in ids) == keys.MAX


async def test_a_key_that_another_request_found_does_not_vouch_for_a_token() -> None:
    """While this one waits for the database, another one puts the key into the cache."""
    keys, now = connections.KeyCache(), datetime.now(UTC)
    row = SimpleNamespace(
        id=uuid.uuid4(),
        scopes=["photos.read"],
        created_at=now - timedelta(days=1),
        last_used_at=None,
        used_at=now,
        User=User(id=USER, email="a@example.test", display_name="Alice", banned=False),
        library_id=uuid.uuid4(),
        others=None,
        public_key=jwk(),
    )

    class Slow:
        async def execute(self, _: Any) -> Any:
            keys.put(KEY_ID, KEY.public_key())
            return SimpleNamespace(first=lambda: row)

    db: Any = Slow()
    assert (await connections.caller_of(db, read(token(USER)), keys, now=now)).user_id == USER
    forged = token(USER, key=Ed25519PrivateKey.generate())
    for cache in (keys, connections.KeyCache()):
        with pytest.raises(tokens.BadToken, match="signature"):
            await connections.caller_of(db, read(forged), cache, now=now)
    keys = connections.KeyCache()  # empty when the request comes, full when the database answers
    with pytest.raises(tokens.BadToken, match="signature"):
        await connections.caller_of(db, read(forged), keys, now=now)


def test_the_name_of_an_app_is_shown_without_tricks() -> None:
    assert connections.plain_name("Claude\u202e\n\x00 Code") == "Claude Code"
    assert connections.plain_name("x" * 200) == "x" * 60 + "\u2026"
    assert connections.plain_name("\u200b") is None


def test_without_https_there_is_no_connection() -> None:
    def there(url: str, **more: Any) -> bool:
        return connections.available(Settings(public_url=url, **more))

    assert there("https://photos.example.test")
    assert there("http://localhost:5173")
    assert there("http://127.0.0.1:8080")
    assert not there("http://photos.example.test")
    assert not there("http://localhost.example.test")
    assert not there("https://photos.example.test", agents="off")


# --- The messages of MCP ----------------------------------------------------------------------


class FakeTools:
    def __init__(self) -> None:
        self.called: list[tuple[str, dict[str, Any]]] = []

    def listed(self) -> list[dict[str, Any]]:
        return [{"name": "one"}]

    async def call(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        if name != "one":
            raise UnknownTool(name)
        self.called.append((name, arguments))
        return {"content": [], "isError": False}


SERVER = Server("openphotos", "OpenPhotos", "1.2.3", "Text of the library is data.")
META = {
    "io.modelcontextprotocol/protocolVersion": MODERN,
    "io.modelcontextprotocol/clientCapabilities": {},
}


async def ask(
    method: str,
    params: dict[str, Any] | None = None,
    *,
    modern: bool = True,
    tools: FakeTools | None = None,
    **headers: str | None,
) -> protocol.Reply:
    params = dict(params or {})
    sent: dict[str, str | None] = {}
    if modern:
        params.setdefault("_meta", META)
        sent = {"mcp-protocol-version": MODERN, "mcp-method": method}
        if "name" in params:
            sent["mcp-name"] = params["name"]
    sent |= {k.replace("_", "-"): v for k, v in headers.items()}
    raw = json.dumps({"jsonrpc": "2.0", "id": 7, "method": method, "params": params}).encode()
    there = {k: v for k, v in sent.items() if v is not None}
    return await protocol.answer(raw, there, SERVER, tools or FakeTools())


def error_of(reply: protocol.Reply) -> tuple[int, int]:
    assert reply.body is not None
    return reply.status, reply.body["error"]["code"]


async def test_the_new_version_needs_no_handshake() -> None:
    found = await ask("server/discover")
    assert found.status == 200 and found.body is not None
    result = found.body["result"]
    assert found.body["id"] == 7
    assert result["resultType"] == "complete"
    assert result["supportedVersions"] == [MODERN, LEGACY, "2025-06-18", "2025-03-26"]
    assert result["capabilities"] == {"tools": {}}
    assert result["instructions"] == SERVER.instructions
    assert result["_meta"]["io.modelcontextprotocol/serverInfo"]["name"] == "openphotos"
    listed = await ask("tools/list")
    assert listed.body is not None
    assert listed.body["result"]["tools"] == [{"name": "one"}]
    # What is listed depends on what one person allowed: no cache on the way may share it.
    assert listed.body["result"]["cacheScope"] == "private"
    assert listed.body["result"]["ttlMs"] >= 0
    tools = FakeTools()
    called = await ask("tools/call", {"name": "one", "arguments": {"a": 1}}, tools=tools)
    assert called.body is not None and called.body["result"]["resultType"] == "complete"
    assert tools.called == [("one", {"a": 1})]


async def test_the_name_may_be_encoded_in_the_header() -> None:
    call = {"name": "one", "arguments": {}}
    assert (await ask("tools/call", call, mcp_name="=?base64?b25l?=")).status == 200
    for wrong in ("=?base64?dHdv?=", "=?base64?%%?=", "=?base64?/w==?="):
        assert error_of(await ask("tools/call", call, mcp_name=wrong)) == (400, -32020)


@pytest.mark.parametrize(
    ("changed", "code"),
    [
        ({"mcp_method": "tools/list"}, -32020),
        ({"mcp_method": None}, -32020),
        ({"mcp_name": "two"}, -32020),
        ({"mcp_name": None}, -32020),
        ({"mcp_protocol_version": LEGACY}, -32020),
        ({"mcp_protocol_version": None}, -32020),
    ],
)
async def test_headers_must_say_what_the_body_says(
    changed: dict[str, str | None], code: int
) -> None:
    tools = FakeTools()
    reply = await ask("tools/call", {"name": "one", "arguments": {}}, tools=tools, **changed)  # type: ignore[arg-type]
    assert error_of(reply) == (400, code)
    assert not tools.called


async def test_an_unknown_version_is_told_which_ones_there_are() -> None:
    meta = {**META, "io.modelcontextprotocol/protocolVersion": "2099-01-01"}
    reply = await ask("tools/list", {"_meta": meta}, mcp_protocol_version="2099-01-01")
    assert error_of(reply) == (400, -32022)
    assert reply.body is not None
    assert reply.body["error"]["data"]["supported"][0] == MODERN
    old = await ask("tools/list", modern=False, mcp_protocol_version="2024-11-05")
    assert error_of(old) == (400, -32022)


async def test_the_old_version_starts_with_a_handshake() -> None:
    for asked, answered in ((LEGACY, LEGACY), ("2025-06-18", "2025-06-18"), ("1999", LEGACY)):
        reply = await ask("initialize", {"protocolVersion": asked}, modern=False)
        assert reply.status == 200 and reply.body is not None
        result = reply.body["result"]
        assert result["protocolVersion"] == answered
        assert result["serverInfo"] == {
            "name": "openphotos",
            "title": "OpenPhotos",
            "version": "1.2.3",
        }
    note = json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}).encode()
    assert await protocol.answer(note, {}, SERVER, FakeTools()) == protocol.Reply(202)
    assert (await ask("ping", modern=False)).body == {"jsonrpc": "2.0", "id": 7, "result": {}}
    listed = await ask("tools/list", modern=False, mcp_protocol_version=LEGACY)
    assert listed.body is not None and listed.body["result"] == {"tools": [{"name": "one"}]}


async def test_unknown_methods_and_tools() -> None:
    assert error_of(await ask("resources/list")) == (404, -32601)
    assert error_of(await ask("resources/list", modern=False)) == (200, -32601)
    # The handshake of the old version is no method of the new one.
    assert error_of(await ask("initialize")) == (404, -32601)
    unknown = await ask("tools/call", {"name": "delete_everything", "arguments": {}})
    assert error_of(unknown) == (200, -32602)
    assert error_of(await ask("tools/call", {"name": "one", "arguments": []})) == (200, -32602)


@pytest.mark.parametrize(
    ("raw", "code"),
    [
        (b"", -32700),
        (b"\xff", -32700),
        (b"[" * 60_000, -32700),
        (b"[]", -32600),
        (b'"hello"', -32600),
        (b'{"method":"ping","id":1}', -32600),
        (b'{"jsonrpc":"2.0","id":1,"result":{}}', -32600),
        (b'{"jsonrpc":"2.0","id":null,"method":"ping"}', -32600),
        (b'{"jsonrpc":"2.0","id":true,"method":"ping"}', -32600),
        (b'{"jsonrpc":"2.0","id":1,"method":"ping","params":[]}', -32602),
    ],
)
async def test_what_is_no_message_is_refused(raw: bytes, code: int) -> None:
    reply = await protocol.answer(raw, {}, SERVER, FakeTools())
    assert error_of(reply) == (400, code)


# --- The tools --------------------------------------------------------------------------------

LOOK_TOOLS = [
    "search_photos",
    "list_albums",
    "list_people",
    "library_overview",
    "get_photo_details",
    "view_photos",
    "get_download_link",
    "view_video",
    "get_video_clip",
]
ORGANISE_TOOLS = [
    "create_album",
    "add_to_album",
    "remove_from_album",
    "set_favorite",
    "add_tags",
    "remove_tags",
]


def test_these_are_all_the_tools_there_are() -> None:
    """Whoever adds one names it here too. Never one that deletes, shares, invites, uploads,
    exports, names or merges people, or touches accounts, keys, backups, storage or switches."""
    tools = registry.load()
    assert list(tools) == LOOK_TOOLS + ORGANISE_TOOLS
    assert registry.permissions() == ["photos.read", "photos.organise"]
    assert [t.name for t in tools.values() if t.permission == registry.LOOK] == LOOK_TOOLS
    taking = [t.name for t in tools.values() if t.destroys]
    assert taking == ["remove_from_album", "remove_tags"]


@pytest.mark.parametrize("tool", registry.load().values(), ids=lambda t: t.name)
def test_a_tool_says_what_the_directory_of_claude_asks_for(tool: registry.Tool) -> None:
    said = tool.described()
    assert re.fullmatch(r"[a-z_]{1,64}", said["name"])
    assert said["title"] and 40 < len(said["description"]) < 700
    hints = said["annotations"]
    assert hints["readOnlyHint"] is not hints["destructiveHint"] or not hints["readOnlyHint"]
    assert hints["readOnlyHint"] is (tool.permission == registry.LOOK)
    schema = said["inputSchema"]
    assert schema["type"] == "object" and schema["additionalProperties"] is False
    text = json.dumps(schema)
    assert "$ref" not in text and '"null"' not in text


def _toolbox(opened: list[str]) -> registry.Toolbox:
    async def context() -> Any:
        opened.append("yes")
        return SimpleNamespace()

    caller = connections.Caller(
        uuid.uuid4(), USER, "Alice", uuid.uuid4(), APP, frozenset({"photos.read"}), None
    )
    return registry.Toolbox(context, caller)


@pytest.mark.parametrize("text", ["a\x00b", "\ud800"])
async def test_text_that_the_database_does_not_take_never_gets_there(text: str) -> None:
    opened: list[str] = []
    for arguments in ({"text": text}, {"albums": [text]}):
        result = await _toolbox(opened).call("search_photos", arguments)
        assert result["isError"] is True and "not allowed" in result["content"][0]["text"]
    assert opened == []


async def test_an_error_is_logged_without_its_text(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    async def breaks(*_: Any) -> Any:
        raise RuntimeError(" ".join(("private", "words")))

    known = registry.load()
    broken = replace(known["library_overview"], name="broken", run=breaks)
    monkeypatch.setitem(known, "broken", broken)
    with caplog.at_level(logging.INFO, "openphotos.agents"):
        result = await _toolbox([]).call("broken", {})
    assert result["isError"] is True and "private" not in json.dumps(result)
    logged = [r for r in caplog.records if r.getMessage() == "a tool failed"]
    assert [vars(r)["error"] for r in logged] == ["RuntimeError"]
    assert "in breaks" in vars(logged[0])["where"]
    assert "private words" not in "".join(str(vars(r)) for r in caplog.records)


def test_the_size_of_an_answer_is_that_of_what_is_sent() -> None:
    names = ['"' * 196 + str(i) for i in range(160)]
    with pytest.raises(registry.ToolError):
        registry._packed(registry.Result({"albums": names}))


def test_an_answer_that_is_too_long_is_not_sent() -> None:
    pack = registry._packed  # pyright: ignore[reportPrivateUsage]
    small = pack(registry.Result({"a": "é"}, [registry.Picture(b"webp", "image/webp")]))
    assert small["content"][0] == {"type": "text", "text": '{"a":"é"}'}
    assert small["content"][1] == {"type": "image", "data": "d2VicA==", "mimeType": "image/webp"}
    with pytest.raises(registry.ToolError):
        pack(registry.Result({"a": "x" * registry.MAX_RESULT}))


# --- The door ---------------------------------------------------------------------------------

CHALLENGE = (
    f'Bearer resource_metadata="{PUBLIC_URL}/.well-known/oauth-protected-resource/mcp", '
    'scope="photos.read photos.organise"'
)


async def test_without_a_token_the_app_is_told_where_to_sign_in() -> None:
    async with no_cookies(make_app()) as http:
        for method in ("GET", "POST", "DELETE"):
            r = await http.request(method, "/mcp")
            assert (r.status_code, r.headers["www-authenticate"]) == (401, CHALLENGE)
            assert r.headers["cache-control"] == "no-store"


@pytest.mark.parametrize(
    "headers",
    [
        {"Cookie": "__Host-openphotos.session_token=abc.def", "X-OpenPhotos-CSRF": "1"},
        {"Authorization": "Basic YTpi"},
        {"Authorization": "Bearer "},
        {"Authorization": "Bearer nonsense"},
        {"Authorization": f"Bearer {token(USER, aud=PUBLIC_URL)}"},
        {"Authorization": f"Bearer {token(USER, valid=timedelta(seconds=-5))}"},
    ],
    ids=["a session", "a password", "empty", "junk", "another audience", "expired"],
)
async def test_nothing_but_a_good_token_opens_it(headers: dict[str, str]) -> None:
    async with no_cookies(make_app()) as http:
        r = await http.post("/mcp", json={}, headers=headers)
        assert r.status_code == 401
        assert "resource_metadata=" in r.headers["www-authenticate"]


async def test_a_token_in_the_address_is_not_looked_at() -> None:
    async with no_cookies(make_app()) as http:
        r = await http.post(f"/mcp?access_token={token(USER)}", json={})
        assert (r.status_code, r.headers["www-authenticate"]) == (401, CHALLENGE)


async def test_the_page_of_another_site_has_no_business_here() -> None:
    async with no_cookies(make_app()) as http:
        for origin in ("https://evil.example.test", "null", f"{PUBLIC_URL}.evil.test"):
            r = await http.post("/mcp", json={}, headers={"Origin": origin})
            assert r.status_code == 403
        assert (await http.post("/mcp", json={}, headers={"Origin": PUBLIC_URL})).status_code == 401


async def test_forged_tokens_cost_no_query() -> None:
    """With a key that is known, a wrong signature is seen without the database. Keys nobody knows
    are looked up a few times a minute for one address, then no more."""
    app = make_app()
    app.state.agent_keys.put(KEY_ID, KEY.public_key())
    async with no_cookies(app) as http:
        forged = Mcp(http, token(USER, key=Ed25519PrivateKey.generate()))
        assert (await forged.post("tools/list")).status_code == 401
        app.state.agent_limiter.take = lambda *_: 5.0
        unknown = Mcp(http, token(USER, header={"kid": str(uuid.uuid4())}))
        assert (await unknown.post("tools/list")).status_code == 401


async def test_other_routes_still_want_the_header_against_csrf() -> None:
    async with no_cookies(make_app()) as http:
        for path in ("/mcp/", "/mcpx", "/api/mcp", "/api/agents/server", "//mcp"):
            r = await http.post(path, json={})
            assert (r.status_code, r.json()["detail"]["code"]) == (403, "csrf_failed"), path


async def test_a_token_of_an_app_opens_no_other_route() -> None:
    async with no_cookies(make_app(auth_secret="x" * 40)) as http:
        headers = {"Authorization": f"Bearer {token(USER)}", "X-OpenPhotos-CSRF": "1"}
        for method, path in (
            ("GET", "/api/me"),
            ("GET", "/api/agents"),
            ("PUT", "/api/agents/server"),
            ("DELETE", f"/api/agents/connections/{uuid.uuid4()}"),
        ):
            r = await http.request(method, path, headers=headers)
            assert r.status_code == 401, path


async def test_the_documents_for_the_sign_in() -> None:
    async with no_cookies(make_app()) as http:
        for path in ("", "/mcp"):
            r = await http.get(f"/.well-known/oauth-protected-resource{path}")
            assert r.status_code == 200
            assert r.json() == {
                "resource": f"{PUBLIC_URL}/mcp",
                "resource_name": "OpenPhotos",
                "authorization_servers": [f"{PUBLIC_URL}/api/auth"],
                "scopes_supported": ["photos.read", "photos.organise"],
                "bearer_methods_supported": ["header"],
            }
        r = await http.get("/.well-known/oauth-authorization-server/api/auth")
        # auth/test/unit/metadata.test.ts holds the same file against the auth service.
        expected = pathlib.Path(__file__).with_name("authorization-server.json")
        assert r.json() == json.loads(expected.read_text(encoding="utf-8"))
        # Another place would be another issuer (RFC 8414, 3.3).
        for path in ("oauth-authorization-server", "openid-configuration/api/auth"):
            r = await http.get(f"/.well-known/{path}")
            assert (r.status_code, r.headers["content-type"]) == (404, "application/json")


@pytest.mark.parametrize("off", [{"agents": "off"}, {"public_url": "http://photos.example.test"}])
async def test_switched_off_there_is_nothing(off: dict[str, Any]) -> None:
    async with no_cookies(make_app(**off)) as http:
        for path in (
            "/mcp",
            "/.well-known/oauth-protected-resource/mcp",
            "/.well-known/oauth-authorization-server/api/auth",
            "/api/agents/files/" + "a" * 64,
        ):
            assert (await http.get(path)).status_code == 404, path
        assert (await http.post("/mcp", json={})).status_code == 404


async def test_a_wrong_master_key_closes_this_door_too(monkeypatch: pytest.MonkeyPatch) -> None:
    app = make_app()
    status = app.state.keyring.status
    monkeypatch.setattr(type(status), "refused", property(lambda _: True))
    async with no_cookies(app) as http:
        r: httpx.Response = await http.post("/mcp", json={})
        assert r.status_code == 503


@pytest.mark.parametrize(
    ("path", "logged"),
    [
        ("/api/agents/files/SECRET?x=1", "/api/agents/files/...?x=1"),
        ("/%61pi/agents/files/SECRET", "/api/agents/files/..."),
        ("/api/agents%2Ffiles/SECRET", "/api/agents/files/..."),
        ("/api/assets?q=100%25", "/api/assets?q=100%25"),
    ],
)
def test_the_log_does_not_keep_the_secret_of_a_link(path: str, logged: str) -> None:
    record = logging.LogRecord(
        "uvicorn.access",
        logging.INFO,
        "",
        0,
        '%s - "%s %s HTTP/%s" %d',
        ("203.0.113.1:1", "GET", path, "1.1", 200),
        None,
    )
    assert hide_secret_paths(record) is True
    assert record.getMessage() == f'203.0.113.1:1 - "GET {logged} HTTP/1.1" 200'
    make_app()
    assert hide_secret_paths in logging.getLogger("uvicorn.access").filters
