"""gzip for the marked JSON answers (openphotos.api.compress), and for nothing else."""

import gzip
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
from fastapi import FastAPI, HTTPException
from starlette.responses import JSONResponse, Response, StreamingResponse

from openphotos.api.compress import MIN_BYTES, CompressMiddleware, compressed

pytestmark = pytest.mark.anyio

ROWS = {"items": [{"id": n, "fileName": f"DSC_{n}.JPG"} for n in range(200)]}


async def pieces() -> AsyncIterator[bytes]:
    for _ in range(3):
        yield b"[" + b"1," * MIN_BYTES + b"1]\n"


app = FastAPI()
app.add_middleware(CompressMiddleware)


@app.get("/rows")
@compressed
async def rows() -> dict[str, Any]:
    return ROWS


@app.get("/small")
@compressed
async def small() -> dict[str, Any]:
    return {"items": []}


@app.get("/refused")
@compressed
async def refused() -> None:
    raise HTTPException(404, "x" * 2 * MIN_BYTES)


@app.get("/stream")
@compressed
async def stream() -> StreamingResponse:
    return StreamingResponse(pieces(), media_type="application/json")


@app.get("/packed")
@compressed
async def packed() -> Response:
    body = gzip.compress(b"[" + b"1," * MIN_BYTES + b"1]")
    return Response(body, media_type="application/json", headers={"Content-Encoding": "gzip"})


@app.get("/picture")
@compressed
async def picture() -> Response:
    return Response(bytes(2 * MIN_BYTES), media_type="image/jpeg")


@app.get("/part")
@compressed
async def part() -> Response:
    headers = {"Content-Range": f"bytes 0-{2 * MIN_BYTES - 1}/9999"}
    return JSONResponse(["x" * 2 * MIN_BYTES], status_code=206, headers=headers)


@app.get("/unmarked")
async def unmarked() -> dict[str, Any]:
    return ROWS


async def get(path: str, accept: str = "gzip, br") -> tuple[httpx.Response, bytes]:
    """The answer, and its bytes as they were sent."""
    transport = httpx.ASGITransport(app=app)
    async with (
        httpx.AsyncClient(transport=transport, base_url="http://test") as api,
        api.stream("GET", path, headers={"Accept-Encoding": accept}) as answer,
    ):
        return answer, b"".join([piece async for piece in answer.aiter_raw()])


async def test_a_large_marked_answer_is_compressed() -> None:
    answer, sent = await get("/rows")
    plain, whole = await get("/rows", accept="identity")
    assert answer.headers["content-encoding"] == "gzip"
    assert int(answer.headers["content-length"]) == len(sent) < len(whole) / 3
    assert gzip.decompress(sent) == whole
    assert "content-encoding" not in plain.headers
    assert int(plain.headers["content-length"]) == len(whole)
    assert answer.headers["vary"] == plain.headers["vary"] == "Accept-Encoding"


@pytest.mark.parametrize("accept", ["", "br", "gzip;q=0"])
async def test_only_for_those_who_accept_it(accept: str) -> None:
    answer, _ = await get("/rows", accept)
    assert "content-encoding" not in answer.headers


@pytest.mark.parametrize(
    "path", ["/small", "/refused", "/stream", "/picture", "/part", "/unmarked"]
)
async def test_everything_else_is_sent_as_it_is(path: str) -> None:
    answer, sent = await get(path)
    _, plain = await get(path, accept="identity")
    assert "content-encoding" not in answer.headers
    assert sent == plain


async def test_a_stream_is_passed_on_piece_by_piece() -> None:
    sent: list[int] = []

    async def receive() -> dict[str, Any]:
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message: Any) -> None:
        if message["type"] == "http.response.body":
            sent.append(len(message["body"]))

    scope = {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.4"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": "/stream",
        "raw_path": b"/stream",
        "query_string": b"",
        "root_path": "",
        "headers": [(b"accept-encoding", b"gzip")],
        "client": None,
        "server": None,
    }
    await app(scope, receive, send)
    assert len([size for size in sent if size]) == 3


async def test_an_answer_that_is_compressed_already_is_left_alone() -> None:
    answer, sent = await get("/packed")
    assert answer.headers["content-encoding"] == "gzip"
    assert gzip.decompress(sent).startswith(b"[1,1")
