"""The worker's health endpoint (CF-2): ``GET /healthz`` on ``OPENPHOTOS_WORKER_HEALTH_PORT``."""

import asyncio
import json
import socket
from collections.abc import AsyncIterator

import pytest

from openphotos import worker as worker_main
from openphotos.config import Settings
from openphotos.jobs.health import DB_CACHE_SECONDS, WorkerHealth, start_health_server

pytestmark = pytest.mark.anyio


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


async def http(port: int, request: bytes) -> tuple[int, dict[str, str], bytes]:
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    try:
        writer.write(request)
        await writer.drain()
        raw = await asyncio.wait_for(reader.read(), timeout=10)
    finally:
        writer.close()
    head, _, body = raw.partition(b"\r\n\r\n")
    lines = head.decode("latin-1").split("\r\n")
    status = int(lines[0].split(" ")[1])
    headers = {k.lower(): v.strip() for k, _, v in (line.partition(":") for line in lines[1:])}
    return status, headers, body


async def get(port: int, path: str = "/healthz", method: str = "GET") -> tuple[int, dict]:
    status, _, body = await http(port, f"{method} {path} HTTP/1.1\r\nHost: x\r\n\r\n".encode())
    return status, json.loads(body) if body else {}


@pytest.fixture
async def served() -> AsyncIterator[tuple[WorkerHealth, int, Clock, list[int]]]:
    clock = Clock()
    pings: list[int] = []
    healthy = {"db": True}

    async def ping() -> None:
        pings.append(1)
        if not healthy["db"]:
            raise ConnectionRefusedError("down")

    health = WorkerHealth(clock=clock, db_ping=ping)
    health.healthy_db = healthy  # type: ignore[attr-defined]  # test handle
    port = free_port()
    server = await start_health_server(health, "127.0.0.1", port)
    try:
        yield health, port, clock, pings
    finally:
        server.close()
        await server.wait_closed()


async def test_503_until_the_job_loop_runs(served) -> None:
    health, port, clock, _ = served
    status, body = await get(port)
    assert status == 503
    assert body["status"] == "unavailable" and body["loop"] == "starting"
    health.phase = "waiting"
    assert (await get(port))[1]["loop"] == "waiting"


async def test_200_while_the_loop_runs_and_the_database_answers(served) -> None:
    health, port, clock, pings = served
    last = {"t": clock.now}
    health.last_cycle = lambda: last["t"]
    health.key_status = lambda: "setup_required"
    health.listening = lambda: True
    health.phase = "running"
    status, body = await get(port)
    assert status == 200
    assert body == {
        "status": "ok",
        "phase": "running",
        "loop": "alive",
        "database": "ok",
        "keys": "setup_required",  # informational: waiting for the owner is healthy
        "listening": True,
        "version": body["version"],
    }
    # The database answer is reused for a few seconds, so probes do not each take a connection.
    await get(port)
    assert len(pings) == 1
    clock.now += DB_CACHE_SECONDS + 0.1
    last["t"] = clock.now
    await get(port)
    assert len(pings) == 2


async def test_503_when_the_database_is_down(served) -> None:
    health, port, clock, _ = served
    health.last_cycle = lambda: clock.now
    health.phase = "running"
    health.healthy_db["db"] = False
    status, body = await get(port)
    assert status == 503 and body["database"] == "unreachable" and body["loop"] == "alive"


async def test_503_when_the_loop_is_stuck(served) -> None:
    health, port, clock, _ = served
    started = clock.now
    health.last_cycle = lambda: started
    health.phase = "running"
    assert (await get(port))[0] == 200
    clock.now += health.stale_after + 1
    status, body = await get(port)
    assert status == 503 and body["loop"] == "stalled"
    health.phase = "stopping"
    assert (await get(port))[1]["loop"] == "stopping"


async def test_other_paths_methods_and_head(served) -> None:
    health, port, clock, _ = served
    health.last_cycle = lambda: clock.now
    health.phase = "running"
    assert (await get(port, "/"))[0] == 404
    assert (await get(port, "/api/health"))[0] == 404
    assert (await get(port, method="POST"))[0] == 405
    assert (await get(port, "/healthz?verbose=1"))[0] == 200
    status, headers, body = await http(port, b"HEAD /healthz HTTP/1.1\r\nHost: x\r\n\r\n")
    assert status == 200 and body == b"" and int(headers["content-length"]) > 0
    assert headers["content-type"] == "application/json"
    assert headers["cache-control"] == "no-store"
    status, _, _ = await http(port, b"garbage\r\n\r\n")
    assert status == 400


def test_off_by_default() -> None:
    assert Settings().worker_health_port is None
    assert Settings(worker_health_port=8081).worker_health_host == "0.0.0.0"  # noqa: S104


async def test_main_serves_health_only_with_a_port(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(worker_main, "install_signal_handlers", lambda *a: None)
    seen: list[WorkerHealth | None] = []

    async def fake_run_worker(settings, stop, hurry, health=None) -> int:  # noqa: ANN001
        seen.append(health)
        if health is not None:
            # The port answers before the database is reached (the platform starts on it).
            status, body = await get(settings.worker_health_port)
            assert status == 503 and body["phase"] == "starting"
        return 0

    monkeypatch.setattr(worker_main, "run_worker", fake_run_worker)
    started: list[int] = []
    real_start = worker_main.start_health_server

    async def spy(health, host, port):  # noqa: ANN001, ANN202
        started.append(port)
        return await real_start(health, "127.0.0.1", port)

    monkeypatch.setattr(worker_main, "start_health_server", spy)
    assert await worker_main._main(Settings(log_format="console")) == 0
    assert seen == [None] and started == []

    port = free_port()
    assert await worker_main._main(Settings(log_format="console", worker_health_port=port)) == 0
    assert started == [port] and isinstance(seen[1], WorkerHealth)
    with pytest.raises(OSError):  # closed again on the way out
        await get(port)


async def test_waiting_for_an_unreachable_database_is_503(monkeypatch: pytest.MonkeyPatch) -> None:
    """The real ``run_worker`` against a closed port: the health endpoint says why."""
    monkeypatch.delenv("OPENPHOTOS_MASTER_KEY", raising=False)
    monkeypatch.delenv("OPENPHOTOS_MASTER_KEY_FILE", raising=False)
    settings = Settings(
        log_format="console",
        database_url="postgresql+psycopg://nobody:x@127.0.0.1:1/none?connect_timeout=1",
    )
    health = WorkerHealth()
    port = free_port()
    server = await start_health_server(health, "127.0.0.1", port)
    stop, hurry = asyncio.Event(), asyncio.Event()
    task = asyncio.create_task(worker_main.run_worker(settings, stop, hurry, health))
    try:
        for _ in range(100):
            if health.phase == "waiting":
                break
            await asyncio.sleep(0.05)
        status, body = await get(port)
        assert status == 503
        assert body["phase"] == "waiting" and body["database"] == "unreachable"
    finally:
        stop.set()
        assert await asyncio.wait_for(task, timeout=30) == 0
        server.close()
        await server.wait_closed()


async def test_running_worker_is_healthy_with_a_database(
    migrated_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Against Postgres: the real worker in setup mode (no key yet) is up and healthy."""
    monkeypatch.delenv("OPENPHOTOS_MASTER_KEY", raising=False)
    monkeypatch.delenv("OPENPHOTOS_MASTER_KEY_FILE", raising=False)
    settings = Settings(log_format="console", database_url=migrated_url, worker_poll_seconds=0.2)
    health = WorkerHealth()
    port = free_port()
    server = await start_health_server(health, "127.0.0.1", port)
    stop, hurry = asyncio.Event(), asyncio.Event()
    task = asyncio.create_task(worker_main.run_worker(settings, stop, hurry, health))
    try:
        body: dict = {}
        for _ in range(200):
            status, body = await get(port)
            if status == 200:
                break
            await asyncio.sleep(0.1)
        assert body["status"] == "ok", body
        assert body["database"] == "ok" and body["loop"] == "alive"
        assert body["keys"] == "setup_required"
    finally:
        stop.set()
        assert await asyncio.wait_for(task, timeout=60) == 0
        server.close()
        await server.wait_closed()
