"""The live-update hub across a lost LISTEN connection, and open streams at shutdown.

The unit tests need no database. The rest need one (required in CI)."""

import asyncio
import json
import logging
import socket
import uuid
from collections.abc import AsyncGenerator
from datetime import datetime

import httpx
import psycopg
import pytest
import uvicorn
from fastapi import FastAPI
from librarykit import Who, add_asset

from openphotos.api.main import GracefulServer
from openphotos.library.events import ChangeHub, event_stream

T0 = datetime(2024, 5, 1, 9, 0, 0)
DEAD_URL = "postgresql://openphotos:x@127.0.0.1:1/openphotos"


def parse(chunk: str) -> dict[str, str]:
    fields: dict[str, str] = {}
    for line in chunk.strip().splitlines():
        name, _, value = line.partition(": ")
        fields[name] = value
    return fields


async def next_event(stream: AsyncGenerator[str, None], seconds: float = 15) -> dict[str, str]:
    while True:
        chunk = await asyncio.wait_for(anext(stream), seconds)
        if chunk.startswith((":", "retry:")):
            continue
        return parse(chunk)


# --- no database -----------------------------------------------------------------------------


def test_the_reconnect_delay_backs_off_and_is_capped() -> None:
    hub = ChangeHub(DEAD_URL, reconnect_delay=1.0, max_reconnect_delay=10.0)
    delays = [hub._delay(n) for n in range(1, 8)]
    assert 0.75 <= delays[0] <= 1.25
    assert 1.5 <= delays[1] <= 2.5 and 3.0 <= delays[2] <= 5.0
    assert all(d <= 12.5 for d in delays)  # the cap, plus its jitter
    assert delays[-1] >= 7.5


@pytest.mark.anyio
async def test_a_listener_that_cannot_connect_keeps_trying_with_growing_waits(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    attempts: list[float] = []

    async def refuse(*args: object, **kwargs: object) -> None:
        attempts.append(asyncio.get_running_loop().time())
        raise psycopg.OperationalError("connection refused")

    monkeypatch.setattr(psycopg.AsyncConnection, "connect", refuse)
    records: list[logging.LogRecord] = []

    class Collect(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            records.append(record)

    logger = logging.getLogger("openphotos.events")
    handler = Collect(logging.WARNING)
    logger.addHandler(handler)
    hub = ChangeHub(DEAD_URL, reconnect_delay=0.02, max_reconnect_delay=0.2)
    hub._ensure_task()
    try:
        await asyncio.sleep(1.0)
        lost = [r for r in records if "change listener lost" in r.getMessage()]
        assert len(lost) >= 4 and len(attempts) >= 4  # kept trying, did not give up
        gaps = [b - a for a, b in zip(attempts, attempts[1:], strict=False)]
        assert gaps[-1] > gaps[0]  # and waited longer each time
        waits = [float(r.getMessage().rsplit("in ", 1)[1].split(" ")[0]) for r in lost]
        assert waits[-1] > waits[0]  # backing off
        assert not hub.listening.is_set()
    finally:
        logger.removeHandler(handler)
        await hub.aclose()


@pytest.mark.anyio
async def test_closing_the_hub_ends_streams_and_refuses_new_ones() -> None:
    hub = ChangeHub(DEAD_URL, reconnect_delay=60)
    async with hub.subscribe(uuid.uuid4()) as sub:
        hub.close()
        assert sub.closed
        item = await asyncio.wait_for(sub.queue.get(), 1)
        assert type(item).__name__ == "Closed"
        sub.offer(item)  # a closed subscription takes nothing more
        assert sub.queue.empty()
    async with hub.subscribe(uuid.uuid4()) as late:
        assert late.closed  # opened during shutdown
    await hub.aclose()


# --- with a database -------------------------------------------------------------------------


def listen_url(app: FastAPI) -> str:
    return app.state.events._listen_url


async def kill_listener(app: FastAPI) -> int:
    """Terminates the backend that holds the hub's LISTEN, as a database restart would."""
    async with await psycopg.AsyncConnection.connect(listen_url(app), autocommit=True) as conn:
        cur = await conn.execute(
            "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
            "WHERE datname = current_database() AND pid <> pg_backend_pid() "
            "AND query LIKE 'LISTEN%'"
        )
        return len(await cur.fetchall())


async def wait_until(predicate, seconds: float = 15) -> None:  # noqa: ANN001
    deadline = asyncio.get_running_loop().time() + seconds
    while not predicate():
        assert asyncio.get_running_loop().time() < deadline, "timed out"
        await asyncio.sleep(0.02)


@pytest.mark.anyio
async def test_streams_recover_after_the_listen_connection_is_lost(
    app: FastAPI, who: Who, api: httpx.AsyncClient
) -> None:
    hub: ChangeHub = app.state.events
    hub._reconnect_delay = 0.05
    lib = who.library()
    await add_asset(app, lib, taken=T0)  # seq 1
    stream = event_stream(
        app.state.sessionmaker,
        hub,
        lib,
        user_id=who.user_id,
        heartbeat=0.2,
    )
    assert (await next_event(stream))["event"] == "hello"
    await asyncio.wait_for(hub.listening.wait(), 15)
    assert await kill_listener(app) >= 1
    await wait_until(lambda: not hub.listening.is_set())
    # Committed while the listener is down: only the table has it.
    missed = await add_asset(app, lib, taken=T0)
    await asyncio.wait_for(hub.listening.wait(), 15)  # reconnected
    seen: list[dict[str, str]] = []
    try:
        while not {"change", "shared-reset"} <= {e["event"] for e in seen}:
            seen.append(await next_event(stream, 5))
    finally:
        await stream.aclose()
    change = next(e for e in seen if e["event"] == "change")
    assert json.loads(change["data"])["id"] == str(missed)  # replayed from library_changes
    # The albums shared with the user may have changed meanwhile: told to reload them.
    assert "shared-reset" in [e["event"] for e in seen]


@pytest.mark.anyio
async def test_a_stream_gets_a_reset_when_too_much_was_missed(
    app: FastAPI, who: Who, monkeypatch: pytest.MonkeyPatch
) -> None:
    import openphotos.library.events as events

    monkeypatch.setattr(events, "REPLAY_LIMIT", 2)
    hub: ChangeHub = app.state.events
    hub._reconnect_delay = 1.5  # long enough to commit four changes while the listener is down
    lib = who.library()
    stream = event_stream(app.state.sessionmaker, hub, lib, heartbeat=0.2)
    try:
        assert (await next_event(stream))["event"] == "hello"
        await asyncio.wait_for(hub.listening.wait(), 15)
        await asyncio.sleep(0.3)
        assert await kill_listener(app) >= 1
        await wait_until(lambda: not hub.listening.is_set())
        for _ in range(4):
            await add_asset(app, lib, taken=T0)
        reset = await next_event(stream, 15)
        assert reset["event"] == "reset" and json.loads(reset["data"]) == {"seq": 4}
    finally:
        await stream.aclose()


@pytest.mark.anyio
async def test_an_idle_connection_is_tested_and_keeps_delivering(app: FastAPI, who: Who) -> None:
    hub: ChangeHub = app.state.events
    hub._probe_interval = 0.1  # test the connection every 100 ms of silence
    lib = who.library()
    stream = event_stream(app.state.sessionmaker, hub, lib, heartbeat=0.2)
    try:
        assert (await next_event(stream))["event"] == "hello"
        await asyncio.wait_for(hub.listening.wait(), 15)
        await asyncio.sleep(0.6)  # several probes
        assert hub.listening.is_set()
        asset = await add_asset(app, lib, taken=T0)
        event = await next_event(stream, 5)
        assert json.loads(event["data"])["id"] == str(asset)
    finally:
        await stream.aclose()


@pytest.mark.anyio
async def test_closing_the_hub_ends_an_open_stream_quickly(app: FastAPI, who: Who) -> None:
    hub: ChangeHub = app.state.events
    lib = who.library()
    stream = event_stream(app.state.sessionmaker, hub, lib, heartbeat=30)
    assert (await next_event(stream))["event"] == "hello"
    await asyncio.wait_for(hub.listening.wait(), 15)
    hub.close()
    with pytest.raises(StopAsyncIteration):
        for _ in range(5):  # a catch-up marker may come first; the end follows at once
            await asyncio.wait_for(anext(stream), 2)


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.mark.anyio
async def test_the_server_shuts_down_with_a_stream_open(app: FastAPI, who: Who) -> None:
    """An open event stream does not hold up a graceful shutdown."""
    port = free_port()
    config = uvicorn.Config(
        app,
        host="127.0.0.1",
        port=port,
        log_config=None,
        lifespan="off",  # the fixture owns the app's startup state
        timeout_graceful_shutdown=30,
    )
    server = GracefulServer(config, app.state.events)
    serving = asyncio.create_task(server.serve())
    try:
        await wait_until(lambda: server.started)
        url = f"http://127.0.0.1:{port}/api/events"
        async with (
            httpx.AsyncClient(timeout=30, trust_env=False) as client,
            client.stream("GET", url) as response,
        ):
            assert response.status_code == 200
            lines = response.aiter_lines()
            seen = ""
            while "hello" not in seen:
                seen += await asyncio.wait_for(anext(lines), 10)
            server.should_exit = True
            loop = asyncio.get_running_loop()
            started = loop.time()
            await asyncio.wait_for(serving, 5)  # the 30 s grace is not used up
            assert loop.time() - started < 3
            # The body ended cleanly instead of being cut.
            async for _ in lines:
                pass
    finally:
        server.should_exit = True
        if not serving.done():
            await asyncio.wait_for(serving, 40)
