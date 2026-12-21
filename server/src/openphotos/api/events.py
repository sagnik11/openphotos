"""``GET /api/events``: Server-Sent Events for the signed-in user's library (OP-030).

The stream and its format are described in ``openphotos.library.events`` and server/README.md,
"Live updates". Reverse proxies must not buffer this response: it carries
``X-Accel-Buffering: no`` (nginx) and ``Cache-Control: no-cache, no-transform``; Caddy flushes
``text/event-stream`` responses immediately.
"""

from typing import Annotated

from fastapi import APIRouter, Depends, Header, Query, Request
from fastapi.responses import StreamingResponse

from openphotos.api.errors import error_responses
from openphotos.api.keys import require_keys_ready
from openphotos.api.library import Lib
from openphotos.auth.deps import Db
from openphotos.library.events import event_stream, parse_last_event_id

router = APIRouter(
    tags=["library"],
    dependencies=[Depends(require_keys_ready)],
    responses=error_responses(401, 409),
)

SSE_HEADERS = {
    "Cache-Control": "no-cache, no-transform",
    "X-Accel-Buffering": "no",
}


@router.get(
    "/events",
    response_class=StreamingResponse,
    responses={200: {"description": "text/event-stream", "content": {"text/event-stream": {}}}},
)
async def events(
    request: Request,
    lib: Lib,
    db: Db,
    last_event_id: Annotated[str | None, Header(max_length=32)] = None,
    since: Annotated[
        int | None,
        Query(ge=0, description="Start after this sync token (when there is no Last-Event-ID)"),
    ] = None,
) -> StreamingResponse:
    """Change notifications for the library: ``hello``, ``change`` and ``reset`` events, with a
    comment every ``OPENPHOTOS_EVENTS_HEARTBEAT_SECONDS``. Resumes after ``Last-Event-ID``.
    Also ``album`` and ``shared-reset`` events for albums shared with the user or by them."""
    start = parse_last_event_id(last_event_id)
    if start is None:
        start = since
    # The stream holds no connection from the pool between events.
    await db.rollback()
    state = request.app.state
    body = event_stream(
        state.sessionmaker,
        state.events,
        lib.library_id,
        user_id=lib.user_id,
        last_event_id=start,
        heartbeat=state.settings.events_heartbeat_seconds,
    )
    return StreamingResponse(body, media_type="text/event-stream", headers=SSE_HEADERS)
