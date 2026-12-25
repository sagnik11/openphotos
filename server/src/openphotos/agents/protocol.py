"""The messages of MCP over Streamable HTTP, as far as a server with tools and no state needs them.

Two generations are spoken at one address (docs/design/connecting-agents.md):

* 2026-07-28: every request says in ``params._meta`` which version it is, and in headers what is in
  the body, which must agree. There is no handshake; ``server/discover`` tells what there is.
* 2025-11-25 and its two predecessors: ``initialize`` first, then the rest. No session is made.

Every answer is one JSON object, never a stream. This module knows nothing of HTTP libraries, of
tokens or of photos: ``Tools`` is what it asks, and ``api.agents`` has checked the caller before.
"""

import base64
import binascii
import json
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Protocol

MODERN = ("2026-07-28",)
LEGACY = ("2025-11-25", "2025-06-18", "2025-03-26")
SUPPORTED = MODERN + LEGACY

PARSE_ERROR = -32700
INVALID_REQUEST = -32600
METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602
HEADER_MISMATCH = -32020
UNSUPPORTED_VERSION = -32022

_META = "io.modelcontextprotocol/"
#: How long an app may keep the list of tools. It changes with the version of the server.
LIST_TTL_MS = 5 * 60 * 1000


@dataclass(frozen=True)
class Reply:
    status: int
    body: dict[str, Any] | None = None  # None: no body


class UnknownTool(Exception):
    pass


class Tools(Protocol):
    """What this connection may use."""

    def listed(self) -> list[dict[str, Any]]:
        """The descriptions of the tools, in a fixed order."""
        ...

    async def call(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        """``content``, ``structuredContent`` and ``isError``. ``UnknownTool``: there is none."""
        ...


@dataclass(frozen=True)
class Server:
    name: str
    title: str
    version: str
    instructions: str

    def info(self) -> dict[str, Any]:
        return {"name": self.name, "title": self.title, "version": self.version}


class _Refused(Exception):
    def __init__(self, status: int, code: int, message: str, data: Any = None) -> None:
        super().__init__(message)
        self.status = status
        self.error = {"code": code, "message": message}
        if data is not None:
            self.error["data"] = data


async def answer(raw: bytes, headers: Mapping[str, str], server: Server, tools: Tools) -> Reply:
    """``headers``: with lower-case names. Whatever ``tools.call`` raises passes through."""
    request_id: str | int | None = None
    try:
        message = _message(raw)
        if "id" not in message:
            # A notification ("initialized", "cancelled"): there is no state for it to change.
            return Reply(202)
        request_id = _id(message["id"])
        method, params = message["method"], message.get("params", {})
        if not isinstance(params, dict):
            raise _Refused(400, INVALID_PARAMS, "params must be an object")
        meta = params.get("_meta")
        version = meta.get(f"{_META}protocolVersion") if isinstance(meta, dict) else None
        if version is not None or headers.get("mcp-protocol-version") in MODERN:
            result = await _modern(method, params, version, headers, server, tools)
        else:
            result = await _legacy(method, params, headers, server, tools)
    except _Refused as refused:
        return Reply(refused.status, {"jsonrpc": "2.0", "id": request_id, "error": refused.error})
    return Reply(200, {"jsonrpc": "2.0", "id": request_id, "result": result})


def _message(raw: bytes) -> dict[str, Any]:
    try:
        message = json.loads(raw)
    except (ValueError, RecursionError):
        raise _Refused(400, PARSE_ERROR, "The body is not JSON") from None
    if isinstance(message, list):
        raise _Refused(400, INVALID_REQUEST, "Send one message at a time, not a batch")
    if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
        raise _Refused(400, INVALID_REQUEST, "Not a JSON-RPC 2.0 message")
    if not isinstance(message.get("method"), str):
        raise _Refused(400, INVALID_REQUEST, "This server sends no requests, so takes no answers")
    return message


def _id(value: Any) -> str | int:
    if isinstance(value, bool) or not isinstance(value, str | int):
        raise _Refused(400, INVALID_REQUEST, "The id must be a string or a whole number")
    return value


def _unsupported(requested: Any) -> _Refused:
    return _Refused(
        400,
        UNSUPPORTED_VERSION,
        "Unsupported protocol version",
        {"supported": list(SUPPORTED), "requested": str(requested)[:100]},
    )


# --- 2026-07-28 -------------------------------------------------------------------------------


async def _modern(
    method: str,
    params: dict[str, Any],
    version: Any,
    headers: Mapping[str, str],
    server: Server,
    tools: Tools,
) -> dict[str, Any]:
    if version is not None and version not in MODERN:
        raise _unsupported(version)
    _same("MCP-Protocol-Version", headers.get("mcp-protocol-version"), version)
    _same("Mcp-Method", headers.get("mcp-method"), method)
    meta = params["_meta"]
    if not isinstance(meta.get(f"{_META}clientCapabilities"), dict):
        raise _Refused(400, INVALID_PARAMS, f"_meta must have {_META}clientCapabilities")

    if method == "server/discover":
        result = {
            "supportedVersions": list(SUPPORTED),
            "capabilities": {"tools": {}},
            "instructions": server.instructions,
            "ttlMs": LIST_TTL_MS,
            "cacheScope": "private",
        }
    elif method == "tools/list":
        # Private: what is listed depends on what the person has allowed.
        result = {"tools": tools.listed(), "ttlMs": LIST_TTL_MS, "cacheScope": "private"}
    elif method == "tools/call":
        _same("Mcp-Name", _decoded(headers.get("mcp-name")), params.get("name"))
        result = await _call(params, tools)
    else:
        raise _Refused(404, METHOD_NOT_FOUND, "Method not found")
    return {
        "resultType": "complete",
        **result,
        "_meta": {f"{_META}serverInfo": server.info()},
    }


def _same(name: str, header: str | None, value: Any) -> None:
    if header is None:
        raise _Refused(400, HEADER_MISMATCH, f"Header mismatch: {name} is missing")
    if header != value:
        raise _Refused(
            400, HEADER_MISMATCH, f"Header mismatch: {name} does not say what the body says"
        )


def _decoded(header: str | None) -> str | None:
    """A header value that may be Base64 of UTF-8 (``=?base64?...?=``)."""
    if header is None or not (header.startswith("=?base64?") and header.endswith("?=")):
        return header
    try:
        return base64.b64decode(header[9:-2], validate=True).decode()
    except (binascii.Error, ValueError):
        raise _Refused(400, HEADER_MISMATCH, "Header mismatch: Mcp-Name is not Base64") from None


# --- 2025-11-25 and before --------------------------------------------------------------------


async def _legacy(
    method: str,
    params: dict[str, Any],
    headers: Mapping[str, str],
    server: Server,
    tools: Tools,
) -> dict[str, Any]:
    if method == "initialize":
        wanted = params.get("protocolVersion")
        return {
            "protocolVersion": wanted if wanted in LEGACY else LEGACY[0],
            "capabilities": {"tools": {}},
            "serverInfo": server.info(),
            "instructions": server.instructions,
        }
    version = headers.get("mcp-protocol-version")
    if version is not None and version not in LEGACY:
        raise _unsupported(version)
    if method == "ping":
        return {}
    if method == "tools/list":
        return {"tools": tools.listed()}
    if method == "tools/call":
        return await _call(params, tools)
    # 200 as these versions have it: the message arrived, and the answer is an error.
    raise _Refused(200, METHOD_NOT_FOUND, "Method not found")


async def _call(params: dict[str, Any], tools: Tools) -> dict[str, Any]:
    name, arguments = params.get("name"), params.get("arguments", {})
    if not isinstance(name, str) or not isinstance(arguments, dict):
        raise _Refused(200, INVALID_PARAMS, "A call has a name and an object of arguments")
    try:
        return await tools.call(name, arguments)
    except UnknownTool:
        raise _Refused(200, INVALID_PARAMS, f"Unknown tool: {name[:64]!r}") from None
