"""Telling the platform that a job was queued, when the worker may be asleep.

``NOTIFY openphotos_jobs`` reaches a worker that runs. On Cloudflare the worker container stops
when there is nothing to do (``OPENPHOTOS_WORKER_SLEEP=on``), so nobody listens then. The API
cannot start a container, but the edge Worker in front of it can: every API response to a request
that queued a job for now carries ``WAKE_HEADER``. The edge starts the worker and removes the
header, so a browser never sees it, and there is no address or secret that could be used to do the
same from outside (docs/design/cloudflare-native.md, section 4.4).

``jobs.queue`` calls ``request_wake`` next to each NOTIFY. Handlers commit before they answer, so
the job is visible by the time the edge acts on the header. A transaction that rolls back after
queuing starts the worker for nothing, which is harmless; a header that gets lost is made good by
the edge's own look at the queue every two minutes.
"""

from contextvars import ContextVar

from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

WAKE_HEADER = "x-openphotos-wake-worker"


class _Request:
    """Shared by everything one request runs, also in threads and child tasks (which get a copy of
    the context, but the same object)."""

    wake = False


_current: ContextVar[_Request | None] = ContextVar("openphotos_wake", default=None)


def request_wake() -> None:
    """A job that can run now was queued. Outside an API request this does nothing."""
    if (request := _current.get()) is not None:
        request.wake = True


class WakeHeaderMiddleware:
    """Adds ``WAKE_HEADER`` to the response of a request that called ``request_wake``."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        request = _Request()

        async def send_with_header(message: Message) -> None:
            if message["type"] == "http.response.start" and request.wake:
                MutableHeaders(scope=message)[WAKE_HEADER] = "1"
            await send(message)

        token = _current.set(request)
        try:
            await self.app(scope, receive, send_with_header)
        finally:
            _current.reset(token)
