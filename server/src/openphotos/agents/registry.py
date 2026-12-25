"""The tools a connected app can use. This is the whole list of what is possible through ``/mcp``:
what is not registered here has no way in, and ``tests/agents/test_agents_units.py`` names them all.

A tool is a function with a model of its arguments:

    @tool("list_albums", title="List albums", permission=LOOK, limit=..., description="...")
    async def list_albums(ctx: Context, args: ListAlbums) -> Result: ...

It works for the person of ``ctx.lib`` and through the same functions as the routes of the app, so
that access rules, filters and location privacy are the same ones. It reads with ``ctx.db``, one
statement at a time; the few that write take ``ctx.writer()``. What the person or the app can put
right is a ``ToolError`` whose text says how.

Import the module with the tools in ``load`` and they are listed, checked for permission and
limited like all others. Pictures are given back with ``Result.pictures``; ``links`` is for a file
that is to be downloaded.
"""

import base64
import importlib
import json
import logging
import time
import traceback
import uuid
from collections.abc import Awaitable, Callable
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, field
from typing import Any, Literal, TypeVar

from fastapi import HTTPException, Request
from pydantic import BaseModel, ConfigDict, ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from openphotos.agents.connections import Caller
from openphotos.agents.protocol import UnknownTool
from openphotos.api.library import LibraryRef
from openphotos.config import Settings
from openphotos.uploads.runtime import RateLimiter

log = logging.getLogger("openphotos.agents")

#: The two permissions (``LOOK`` and ``ORGANISE`` in auth/src/connect.ts).
LOOK = "photos.read"
ORGANISE = "photos.organise"

#: Claude refuses a result of more characters (docs/design/connecting-agents.md).
MAX_RESULT = 140_000


@dataclass(frozen=True)
class Limit:
    """How often a connection may use the tools that share it. ``ANY`` counts every call."""

    name: str
    per_minute: int


ANY = Limit("any", 120)
PICTURES = Limit("pictures", 20)
LINKS = Limit("links", 20)
FRAMES = Limit("frames", 12)
CLIPS = Limit("clips", 6)
CHANGES = Limit("changes", 30)


class ToolError(Exception):
    """Something the app or the person can put right. The text goes to the app."""


class MissingPermission(Exception):
    def __init__(self, permission: str) -> None:
        super().__init__(permission)
        self.permission = permission


class Args(BaseModel):
    """The arguments of a tool. An unknown one is refused, so that a mistake is not overlooked."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


@dataclass(frozen=True)
class Picture:
    data: bytes
    mime: Literal["image/webp", "image/jpeg"]


@dataclass(frozen=True)
class Result:
    """What a tool found: ``data`` as a JSON object, with the pictures it speaks of, in order."""

    data: dict[str, Any]
    pictures: list[Picture] = field(default_factory=list)


@dataclass(frozen=True)
class Context:
    request: Request
    caller: Caller
    lib: LibraryRef
    db: AsyncSession  # every statement on its own (``db.session.create_reader``)

    @property
    def state(self) -> Any:
        return self.request.app.state

    @property
    def settings(self) -> Settings:
        return self.state.settings

    def reader(self) -> AbstractAsyncContextManager[AsyncSession]:
        """Another session that only reads, for statements side by side."""
        return self.state.reader()

    def writer(self) -> AbstractAsyncContextManager[AsyncSession]:
        return self.state.sessionmaker()

    def address(self, path: str) -> str:
        """A page of the app, or a link."""
        return self.settings.public_url + path


Run = Callable[[Context, Any], Awaitable[Result]]
Function = TypeVar("Function", bound=Callable[..., Awaitable[Result]])


@dataclass(frozen=True)
class Tool:
    name: str
    title: str
    description: str
    permission: str
    args: type[Args]
    run: Run
    limit: Limit | None
    reads: bool
    destroys: bool

    def described(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "title": self.title,
            "description": self.description,
            "inputSchema": schema_of(self.args),
            "annotations": {
                "title": self.title,
                "readOnlyHint": self.reads,
                "destructiveHint": self.destroys,
                "openWorldHint": False,
            },
        }


_TOOLS: dict[str, Tool] = {}
_MODULES = (
    "openphotos.agents.look",
    "openphotos.agents.video",
    "openphotos.agents.organise",
)


def tool(
    name: str,
    *,
    title: str,
    description: str,
    args: type[Args],
    permission: str,
    limit: Limit | None = None,
    destroys: bool = False,
) -> Callable[[Function], Function]:
    """Registers a tool. One with ``LOOK`` changes nothing in the library."""

    def register(run: Function) -> Function:
        if name in _TOOLS:
            raise ValueError(f"there are two tools with the name {name}")
        _TOOLS[name] = Tool(
            name=name,
            title=title,
            description=" ".join(description.split()),
            permission=permission,
            args=args,
            run=run,
            limit=limit,
            reads=permission == LOOK,
            destroys=destroys,
        )
        return run

    return register


def load() -> dict[str, Tool]:
    """Every tool of this version, in the order in which they are listed."""
    for module in _MODULES:
        importlib.import_module(module)
    return _TOOLS


def permissions() -> list[str]:
    """Those that have a tool. The page that asks the person offers no other."""
    used = {t.permission for t in load().values()}
    return [p for p in (LOOK, ORGANISE) if p in used]


def schema_of(model: type[BaseModel]) -> dict[str, Any]:
    """The JSON schema of the arguments, without what only repeats the names of the fields."""
    schema = model.model_json_schema()
    if "$defs" in schema:
        raise ValueError(f"{model.__name__}: use plain types, so that the schema has no $ref")
    schema.pop("title", None)
    schema.pop("description", None)
    schema.setdefault("properties", {})
    for prop in schema["properties"].values():
        prop.pop("title", None)
        # ``X | None = None`` means that it can be left out.
        kinds = [k for k in prop.get("anyOf", []) if k != {"type": "null"}]
        if len(kinds) == 1:
            del prop["anyOf"]
            prop.update(kinds[0])
        if prop.get("default", ...) in (None, []):
            prop.pop("default", None)
    return schema


class Toolbox:
    """The tools for one request (``protocol.Tools``)."""

    def __init__(self, open_context: Callable[[], Awaitable[Context]], caller: Caller) -> None:
        self._open = open_context
        self._caller = caller

    def listed(self) -> list[dict[str, Any]]:
        return [t.described() for t in load().values() if t.permission in self._caller.scopes]

    async def call(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        found = load().get(name)
        if found is None:
            raise UnknownTool(name)
        if found.permission not in self._caller.scopes:
            raise MissingPermission(found.permission)
        started, outcome = time.monotonic(), "ok"
        try:
            result = await self._run(found, arguments)
            return _packed(result)
        except ToolError as exc:
            outcome = "refused"
            return _error(str(exc))
        except HTTPException as exc:  # what the routes of the app would have answered
            outcome = f"refused {exc.status_code}"
            return _error(_message(exc))
        except Exception as exc:
            outcome = "failed"
            # Not its text: an error of the database repeats what was asked for.
            log.error(
                "a tool failed",
                extra={
                    "tool": name,
                    "error": type(exc).__name__,
                    "where": "".join(traceback.format_tb(exc.__traceback__)),
                },
            )
            return _error(
                "The photo server could not finish this. Try once more; if it fails again, "
                "the server's log says why."
            )
        finally:
            # Never what was asked for or found: that is about the person's photos.
            log.info(
                "tool",
                extra={
                    "tool": name,
                    "outcome": outcome,
                    "ms": round((time.monotonic() - started) * 1000),
                    "connection": str(self._caller.connection_id),
                },
            )

    async def _run(self, found: Tool, arguments: dict[str, Any]) -> Result:
        if not _is_text(arguments):
            raise ToolError("These arguments do not work. A character in them is not allowed.")
        try:
            args = found.args.model_validate(arguments)
        except ValidationError as exc:
            raise ToolError(_wrong(exc)) from None
        ctx = await self._open()
        if found.limit is not None:
            limit(ctx.state.agent_limiter, found.limit, self._caller.connection_id)
        return await found.run(ctx, args)


def _is_text(arguments: dict[str, Any]) -> bool:
    """False: with a NUL or half a character, which the database does not take."""
    try:
        said = json.dumps(arguments, ensure_ascii=False).encode()
    except UnicodeEncodeError:
        return False
    return b"\\u0000" not in said


def limit(limiter: RateLimiter, which: Limit, connection_id: uuid.UUID) -> None:
    wait = limiter.take(which.name, connection_id, which.per_minute)
    if wait > 0:
        raise ToolError(
            f"This is possible {which.per_minute} times a minute. "
            f"Wait {max(1, round(wait))} seconds, then go on."
        )


def _message(exc: HTTPException) -> str:
    detail: Any = exc.detail
    message = detail.get("message") if isinstance(detail, dict) else None
    return str(message or "The photo server refused this.")


def _wrong(exc: ValidationError) -> str:
    """Which argument is wrong and why, without repeating what was sent."""
    said = []
    for error in exc.errors(include_input=False, include_url=False)[:5]:
        where = ".".join(str(part) for part in error["loc"]) or "arguments"
        said.append(f"{where[:80]}: {error['msg']}")
    return "These arguments do not work. " + "; ".join(said)


def _error(message: str) -> dict[str, Any]:
    return {"content": [{"type": "text", "text": message}], "isError": True}


def _packed(result: Result) -> dict[str, Any]:
    """Names and texts of the library are values of JSON fields and nowhere else. The same JSON is
    there as text, for apps that do not read ``structuredContent``."""
    text = json.dumps(result.data, ensure_ascii=False, separators=(",", ":"))
    content: list[dict[str, Any]] = [{"type": "text", "text": text}]
    for picture in result.pictures:
        encoded = base64.b64encode(picture.data).decode()
        content.append({"type": "image", "data": encoded, "mimeType": picture.mime})
    packed = {"content": content, "structuredContent": result.data, "isError": False}
    if len(json.dumps(packed, ensure_ascii=False)) > MAX_RESULT:
        raise ToolError("The answer is too long. Ask for fewer at a time.")
    return packed
