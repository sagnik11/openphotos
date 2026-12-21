"""Library pieces that need no database: cursors, rows, If-Match, notifications, queues."""

import uuid
from datetime import UTC, datetime

import pytest

from openphotos.api.library import _matches
from openphotos.db.models import Asset
from openphotos.library.changes import ChangeRecord
from openphotos.library.events import (
    CATCH_UP,
    QUEUE_SIZE,
    ChangeHub,
    Subscription,
    change_event,
    format_event,
    parse_last_event_id,
    parse_notification,
)
from openphotos.library.listing import BadCursor, decode_cursor, encode_cursor
from openphotos.library.rows import to_row

ID = uuid.UUID("01940000-0000-7000-8000-000000000001")
LIB = uuid.UUID("01940000-0000-7000-8000-0000000000a1")


def test_cursor_round_trip_and_rejects_junk() -> None:
    key = datetime(2024, 5, 1, 9, 0, 0, 123456)
    cursor = encode_cursor(key, ID)
    assert "=" not in cursor and "/" not in cursor and "+" not in cursor
    assert decode_cursor(cursor) == (key, ID)
    for junk in ("", "abc", "W10", encode_cursor(key, ID)[:-3] + "!!!"):
        with pytest.raises(BadCursor):
            decode_cursor(junk)


def test_if_match() -> None:
    assert _matches(None, 3)
    assert _matches('"3"', 3)
    assert _matches('W/"3"', 3)
    assert _matches("3", 3)
    assert _matches('"1", "3"', 3)
    assert _matches("*", 3)
    assert not _matches('"2"', 3)


def asset(**over: object) -> Asset:
    values: dict[str, object] = {
        "id": ID,
        "library_id": LIB,
        "kind": "photo",
        "mime": "image/jpeg",
        "file_name": "a.jpg",
        "taken_at_local": datetime(2024, 5, 1, 9, 0, 0),
        "taken_at_sort": datetime(2024, 5, 1, 9, 0, 0),
        "uploaded_at": datetime(2026, 1, 1, tzinfo=UTC),
        "favorite": False,
        "rev": 1,
        "preview_status": None,
    }
    values.update(over)
    return Asset(**values)


def test_rows_for_photos_and_videos() -> None:
    row = to_row(asset(), None, {"thumb": "t1"})
    assert row.preview_status == "pending" and row.video_status is None
    assert row.taken_at.local == "2024-05-01T09:00:00"
    assert row.sort_key == "2024-05-01T09:00:00.000000"
    wire = row.model_dump(mode="json", by_alias=True)
    assert {"takenAt", "sortKey", "previewStatus", "videoStatus", "fileName"} <= set(wire)

    video = asset(kind="video", mime="video/quicktime", preview_status="ready")
    assert to_row(video, None, {"original": "o"}).video_status == "pending"
    assert to_row(video, "pending", {"original": "o"}).video_status == "pending"
    assert to_row(video, "failed", {"original": "o"}).video_status == "failed"
    proxied = to_row(video, "ready", {"original": "o", "video": "p"})
    assert proxied.video_status == "ready" and proxied.variants["video"] == "p"
    for status in ("direct", "off", "skipped"):
        plays = to_row(video, status, {"original": "o"})
        assert plays.video_status == "ready" and plays.variants["video"] == "o"
    assert to_row(asset(preview_status="weird"), None, {}).preview_status == "pending"


def test_notifications_and_event_format() -> None:
    payload = f'{{"library": "{LIB}", "seq": 7, "entity": "asset", "id": "{ID}", "op": "delete"}}'
    parsed = parse_notification(payload)
    assert parsed is not None
    assert parsed == (LIB, ChangeRecord(7, "asset", ID, "delete"))
    assert parse_notification("{}") is None
    assert parse_notification("not json") is None
    assert change_event(parsed[1]) == (
        f'id: 7\nevent: change\ndata: {{"seq":7,"entity":"asset","id":"{ID}","op":"delete"}}\n\n'
    )
    assert format_event("hello", {"seq": 0}, 0) == 'id: 0\nevent: hello\ndata: {"seq":0}\n\n'
    assert parse_last_event_id(" 12 ") == 12
    assert parse_last_event_id("-1") is None
    assert parse_last_event_id("x") is None
    assert parse_last_event_id(None) is None


@pytest.mark.anyio
async def test_hub_dispatches_by_library_and_survives_overflow() -> None:
    hub = ChangeHub("postgresql://invalid.invalid/none", reconnect_delay=60)
    other = uuid.uuid4()
    try:
        async with hub.subscribe(LIB) as mine, hub.subscribe(other) as theirs:
            hub.dispatch(
                f'{{"library": "{LIB}", "seq": 1, "entity": "asset", "id": "{ID}", "op": "upsert"}}'
            )
            assert mine.queue.qsize() == 1 and theirs.queue.qsize() == 0
            hub.dispatch("garbage")
            assert mine.queue.qsize() == 1
        assert hub._subs == {}  # noqa: SLF001
    finally:
        await hub.aclose()

    sub = Subscription(LIB)
    for i in range(QUEUE_SIZE + 5):
        sub.offer(ChangeRecord(i, "asset", ID, "upsert"))
    # A stream that falls behind drops its backlog and catches up from the table instead.
    assert sub.queue.qsize() <= QUEUE_SIZE
    items = []
    while not sub.queue.empty():
        items.append(sub.queue.get_nowait())
    assert CATCH_UP in items
