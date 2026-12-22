"""The worker's health endpoint: ``GET /healthz`` on ``OPENPHOTOS_WORKER_HEALTH_PORT``.

The worker has no HTTP server of its own. A platform that starts a container only once a port
answers, and watches it through that port (Cloudflare Containers, design cloudflare-native.md),
gets this one. It is off unless the port is set, so Compose is unchanged.

``GET /healthz`` (and ``HEAD``) answers

* ``200`` when the job loop went round recently and the database answered ``SELECT 1``;
* ``503`` otherwise: still starting or waiting for the database, the loop stuck, the database
  unreachable, or the worker stopping (``phase`` says so from the first SIGTERM on, while running
  jobs still have their grace period; a second SIGTERM would end that, so look before sending one).

The body is a small JSON object, for example
``{"status": "ok", "loop": "alive", "database": "ok", "keys": "ready", "listening": true}``.
``keys`` is informational: in setup mode the worker is healthy while it waits for the owner (a
key refusal ends the process with exit code 3 instead). Any other path is 404, any other method
405.

``POST /sleep`` (only with ``OPENPHOTOS_WORKER_SLEEP=on``; 404 otherwise) asks the worker to stop
because nothing needs it (``Worker.go_to_sleep``). ``200`` means yes: the worker exits right after
the answer, whose ``wakeInSeconds`` says when to start it again at the latest. ``409`` means it
has work, ``503`` that it could not tell; it then carries on. ``/healthz`` says in
``sleepInSeconds`` when asking is worth it (null while a job runs). The port is for the platform
only and must never be published.

The listener speaks just enough HTTP/1.1 for probes: one request per connection, no body.
"""

import asyncio
import contextlib
import json
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from openphotos import __version__

log = logging.getLogger("openphotos.worker")

PATH = "/healthz"
SLEEP_PATH = "/sleep"
SLEEP_TIMEOUT = 10.0
MAX_REQUEST_BYTES = 8 * 1024
READ_TIMEOUT = 5.0
DB_TIMEOUT = 3.0
DB_CACHE_SECONDS = 5.0

DbPing = Callable[[], Awaitable[None]]


@dataclass(frozen=True)
class Sleep:
    """How the endpoint reaches a worker that may sleep. ``go`` returns the answer's body when the
    worker agreed, else the reason; ``stop`` then ends the process."""

    due_in: Callable[[], float | None]
    go: Callable[[], Awaitable[dict[str, Any] | str]]
    stop: Callable[[], None]


@dataclass
class WorkerHealth:
    """What ``/healthz`` reports. ``worker.main`` updates the phase; the job loop's progress is
    read from ``last_cycle`` (``Worker.last_cycle``), the key status from ``key_status``."""

    #: How long the loop may go without starting a cycle before it counts as stuck.
    stale_after: float = 60.0
    phase: str = "starting"  # starting | waiting | running | stopping
    db_ping: DbPing | None = None
    last_cycle: Callable[[], float | None] = lambda: None
    key_status: Callable[[], str | None] = lambda: None
    listening: Callable[[], bool] = lambda: False
    sleep: Sleep | None = None
    #: Whether the process was asked to stop; running jobs may still have their grace period.
    stopping: Callable[[], bool] = lambda: False
    clock: Callable[[], float] = time.monotonic
    _db_ok: bool = False
    _db_checked: float = float("-inf")
    _db_lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    def current_phase(self) -> str:
        return "stopping" if self.stopping() else self.phase

    def loop_alive(self) -> bool:
        if self.current_phase() != "running":
            return False
        last = self.last_cycle()
        return last is not None and self.clock() - last <= self.stale_after

    async def database_ok(self) -> bool:
        """``SELECT 1`` with a deadline; the answer is reused for a few seconds, so frequent
        probes do not each take a connection."""
        if self.db_ping is None:
            return False
        async with self._db_lock:
            if self.clock() - self._db_checked < DB_CACHE_SECONDS:
                return self._db_ok
            try:
                await asyncio.wait_for(self.db_ping(), timeout=DB_TIMEOUT)
                ok = True
            except Exception as exc:
                log.warning("health check: the database did not answer (%s)", type(exc).__name__)
                ok = False
            self._db_ok, self._db_checked = ok, self.clock()
            return ok

    async def report(self) -> tuple[int, dict[str, Any]]:
        alive = self.loop_alive()
        db = await self.database_ok()
        phase = self.current_phase()
        healthy = alive and db
        body: dict[str, Any] = {
            "status": "ok" if healthy else "unavailable",
            "phase": phase,
            "loop": "alive" if alive else ("stalled" if phase == "running" else phase),
            "database": "ok" if db else "unreachable",
            "keys": self.key_status(),
            "listening": self.listening(),
            "version": __version__,
        }
        if self.sleep is not None:
            body["sleepInSeconds"] = self.sleep.due_in()
        return (200 if healthy else 503), body

    async def go_to_sleep(self, sleep: Sleep) -> tuple[int, dict[str, Any]]:
        if self.current_phase() != "running":
            return 503, {"status": self.current_phase()}
        try:
            answer = await asyncio.wait_for(sleep.go(), timeout=SLEEP_TIMEOUT)
        except Exception as exc:
            log.warning("could not decide whether to sleep (%s)", type(exc).__name__)
            return 503, {"status": "unavailable"}
        if isinstance(answer, str):
            return 409, {"status": "busy", "reason": answer}
        self.phase = "stopping"
        return 200, {"status": "asleep", **answer}


_REASONS = {
    200: "OK",
    400: "Bad Request",
    404: "Not Found",
    405: "Method Not Allowed",
    409: "Conflict",
    503: "Service Unavailable",
}


async def _read_request(reader: asyncio.StreamReader) -> tuple[str, str] | None:
    """The method and path of one request; the headers are read and ignored."""
    try:
        head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout=READ_TIMEOUT)
    except (asyncio.IncompleteReadError, asyncio.LimitOverrunError, TimeoutError):
        return None
    line = head.split(b"\r\n", 1)[0].decode("latin-1")
    parts = line.split(" ")
    if len(parts) != 3 or not parts[2].startswith("HTTP/"):
        return None
    return parts[0], parts[1].split("?", 1)[0]


async def _respond(
    writer: asyncio.StreamWriter, status: int, body: dict[str, Any], *, head: bool = False
) -> None:
    payload = json.dumps(body, separators=(",", ":")).encode()
    headers = [
        f"HTTP/1.1 {status} {_REASONS.get(status, 'Error')}",
        "Content-Type: application/json",
        f"Content-Length: {len(payload)}",
        "Cache-Control: no-store",
        "Connection: close",
    ]
    writer.write(("\r\n".join(headers) + "\r\n\r\n").encode("latin-1"))
    if not head:
        writer.write(payload)
    await writer.drain()


Handler = Callable[[asyncio.StreamReader, asyncio.StreamWriter], Awaitable[None]]


def handler(health: WorkerHealth) -> Handler:
    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            request = await _read_request(reader)
            if request is None:
                await _respond(writer, 400, {"status": "bad_request"})
                return
            method, path = request
            if path == SLEEP_PATH and method == "POST" and health.sleep is not None:
                status, body = await health.go_to_sleep(health.sleep)
                try:
                    await _respond(writer, status, body)
                finally:
                    if status == 200:  # also when the answer got lost: nothing is claimed any more
                        health.sleep.stop()
            elif path != PATH:
                await _respond(writer, 404, {"status": "not_found"})
            elif method not in ("GET", "HEAD"):
                await _respond(writer, 405, {"status": "method_not_allowed"})
            else:
                status, body = await health.report()
                await _respond(writer, status, body, head=method == "HEAD")
        except (ConnectionError, OSError):
            pass
        finally:
            with contextlib.suppress(Exception):
                writer.close()
                await writer.wait_closed()

    return handle


async def start_health_server(health: WorkerHealth, host: str, port: int) -> asyncio.Server:
    server = await asyncio.start_server(handler(health), host, port, limit=MAX_REQUEST_BYTES)
    log.info("worker health endpoint listening", extra={"host": host, "port": port, "path": PATH})
    return server
