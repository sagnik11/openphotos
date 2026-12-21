"""Live updates (OP-030): the SSE stream against Postgres LISTEN/NOTIFY, resume with
Last-Event-ID, and the route's headers. Needs a database (required in CI)."""

import asyncio
import json
from collections.abc import AsyncGenerator
from datetime import datetime

import httpx
import pytest
from fastapi import FastAPI
from librarykit import Who, add_asset, call

from openphotos.library.events import event_stream

T0 = datetime(2024, 5, 1, 9, 0, 0)


def parse(chunk: str) -> dict[str, str]:
    fields: dict[str, str] = {}
    for line in chunk.strip().splitlines():
        name, _, value = line.partition(": ")
        fields[name] = value
    return fields


async def next_event(stream: AsyncGenerator[str, None]) -> dict[str, str]:
    """The next event, skipping keep-alive comments and the retry line."""
    while True:
        chunk = await asyncio.wait_for(anext(stream), 15)
        if chunk.startswith((":", "retry:")):
            continue
        return parse(chunk)


@pytest.mark.anyio
async def test_stream_emits_a_change_after_notify(
    app: FastAPI, who: Who, api: httpx.AsyncClient
) -> None:
    lib = who.library()
    asset = await add_asset(app, lib, taken=T0)  # seq 1
    stream = event_stream(app.state.sessionmaker, app.state.events, lib, heartbeat=0.2)
    try:
        hello = await next_event(stream)
        assert hello["event"] == "hello" and hello["id"] == "1"
        assert json.loads(hello["data"]) == {"seq": 1}
        await asyncio.wait_for(app.state.events.listening.wait(), 15)

        assert (await api.put(f"/api/assets/{asset}/favorite")).status_code == 200
        change = await next_event(stream)
        assert change["event"] == "change" and change["id"] == "2"
        assert json.loads(change["data"]) == {
            "seq": 2,
            "entity": "asset",
            "id": str(asset),
            "op": "upsert",
        }
        await api.post("/api/assets/trash", json={"assetIds": [str(asset)]})
        gone = await next_event(stream)
        assert json.loads(gone["data"])["op"] == "delete" and gone["id"] == "3"
        created = (await api.post("/api/albums", json={"name": "Trip"})).json()
        album = await next_event(stream)
        assert json.loads(album["data"])["entity"] == "album"
        assert json.loads(album["data"])["id"] == created["id"]
    finally:
        await stream.aclose()


@pytest.mark.anyio
async def test_other_libraries_changes_are_not_sent(
    app: FastAPI, who: Who, api: httpx.AsyncClient
) -> None:
    mine, theirs = who.library("alice"), who.library("bob")
    stream = event_stream(app.state.sessionmaker, app.state.events, mine, heartbeat=0.2)
    try:
        assert (await next_event(stream))["event"] == "hello"
        await asyncio.wait_for(app.state.events.listening.wait(), 15)
        await add_asset(app, theirs, taken=T0)
        own = await add_asset(app, mine, taken=T0)
        event = await next_event(stream)
        assert json.loads(event["data"])["id"] == str(own)
    finally:
        await stream.aclose()


@pytest.mark.anyio
async def test_last_event_id_replays_what_was_missed(app: FastAPI, who: Who) -> None:
    lib = who.library()
    ids = [await add_asset(app, lib, taken=T0) for _ in range(3)]  # seq 1, 2, 3
    stream = event_stream(
        app.state.sessionmaker, app.state.events, lib, last_event_id=1, heartbeat=0.2
    )
    try:
        first = await next_event(stream)
        second = await next_event(stream)
        assert [first["id"], second["id"]] == ["2", "3"]
        assert [json.loads(e["data"])["id"] for e in (first, second)] == [str(i) for i in ids[1:]]
        # Then live: a later change follows without a repeat.
        await asyncio.wait_for(app.state.events.listening.wait(), 15)
        newer = await add_asset(app, lib, taken=T0)
        third = await next_event(stream)
        assert third["id"] == "4" and json.loads(third["data"])["id"] == str(newer)
    finally:
        await stream.aclose()


@pytest.mark.anyio
async def test_a_last_event_id_from_the_future_starts_fresh(app: FastAPI, who: Who) -> None:
    lib = who.library()
    await add_asset(app, lib, taken=T0)
    stream = event_stream(
        app.state.sessionmaker, app.state.events, lib, last_event_id=99, heartbeat=0.2
    )
    try:
        hello = await next_event(stream)
        assert hello["event"] == "hello" and hello["id"] == "1"
    finally:
        await stream.aclose()


@pytest.mark.anyio
async def test_heartbeats_keep_the_stream_open(app: FastAPI, who: Who) -> None:
    stream = event_stream(app.state.sessionmaker, app.state.events, who.library(), heartbeat=0.1)
    try:
        chunks = [await asyncio.wait_for(anext(stream), 10) for _ in range(4)]
        assert chunks[0] == "retry: 3000\n\n"
        assert parse(chunks[1])["event"] == "hello"
        assert ": ping\n\n" in chunks[2:]
    finally:
        await stream.aclose()


@pytest.mark.anyio
async def test_route_headers_and_resume_header(app: FastAPI, who: Who) -> None:
    lib = who.library()
    await add_asset(app, lib, taken=T0)
    await add_asset(app, lib, taken=T0)
    reply = await call(app, "/api/events", headers={"Last-Event-ID": "1"}, chunks=2)
    assert reply.status == 200
    assert reply.headers["content-type"].startswith("text/event-stream")
    assert reply.headers["cache-control"] == "no-cache, no-transform"
    assert reply.headers["x-accel-buffering"] == "no"
    text = reply.body.decode()
    assert text.startswith("retry: 3000\n\n")
    assert "id: 2\nevent: change\n" in text


@pytest.mark.anyio
async def test_events_need_a_session(app: FastAPI, migrated_url: str) -> None:
    reply = await call(app, "/api/events", chunks=1)
    assert reply.status == 401
