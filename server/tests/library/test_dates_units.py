"""Date-correction arithmetic (OP-042): the pure functions, no database."""

from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from openphotos.library.dates import (
    DateEditError,
    Stamp,
    Zone,
    apply_set,
    apply_shift,
    apply_zone,
    offset_at_instant,
    offset_at_wall,
)

BERLIN = Zone(name="Europe/Berlin")
NYC = Zone(name="America/New_York")
NYC_ZONE = ZoneInfo("America/New_York")


def stamp(local: str, offset: int | None) -> Stamp:
    wall = datetime.fromisoformat(local)
    utc = None if offset is None else (wall - timedelta(minutes=offset)).replace(tzinfo=UTC)
    return Stamp(wall, offset, utc)


def test_set_keeps_the_offset_unless_a_zone_is_given() -> None:
    cur = stamp("2023-07-14T10:02:00", 120)
    new = apply_set(cur, datetime(2020, 1, 2, 3, 4, 5), None)
    assert (new.local, new.offset_min) == (datetime(2020, 1, 2, 3, 4, 5), 120)
    assert new.utc == datetime(2020, 1, 2, 1, 4, 5, tzinfo=UTC)
    assert apply_set(cur, new.local, Zone(offset_min=None)).utc is None  # explicitly unknown
    assert apply_set(None, new.local, None).offset_min is None


def test_set_with_a_named_zone_uses_the_offset_at_that_wall_clock() -> None:
    winter = apply_set(None, datetime(2024, 1, 15, 12, 0), BERLIN)
    summer = apply_set(None, datetime(2024, 7, 15, 12, 0), BERLIN)
    assert (winter.offset_min, summer.offset_min) == (60, 120)
    assert summer.utc == datetime(2024, 7, 15, 10, 0, tzinfo=UTC)


def test_dst_gap_and_overlap_in_a_named_zone() -> None:
    # 2024-03-31 02:30 does not exist in Berlin: the offset before the change (+01:00).
    assert apply_set(None, datetime(2024, 3, 31, 2, 30), BERLIN).offset_min == 60
    # 2024-10-27 02:30 happens twice: the first one (+02:00).
    assert apply_set(None, datetime(2024, 10, 27, 2, 30), BERLIN).offset_min == 120
    assert offset_at_wall(NYC_ZONE, datetime(2024, 11, 3, 1, 30)) == -240
    assert offset_at_instant(NYC_ZONE, datetime(2024, 11, 3, 6, 30, tzinfo=UTC)) == -300


def test_shift_is_wall_clock_arithmetic_across_a_dst_change() -> None:
    # Camera clock was one hour slow; the zone's offset stays at the camera's.
    cur = stamp("2024-03-31T01:30:00", 60)
    new = apply_shift(cur, timedelta(hours=1))
    assert new.local == datetime(2024, 3, 31, 2, 30) and new.offset_min == 60
    assert new.utc == datetime(2024, 3, 31, 1, 30, tzinfo=UTC)
    back = apply_shift(stamp("2023-07-14T10:02:00", 120), timedelta(days=-1, hours=-1))
    assert back.local == datetime(2023, 7, 13, 9, 2)


def test_shift_without_a_zone_moves_a_known_instant() -> None:
    cur = Stamp(datetime(2023, 7, 14, 10, 2), None, datetime(2023, 7, 14, 10, 2, tzinfo=UTC))
    new = apply_shift(cur, timedelta(minutes=90))
    assert new.local == datetime(2023, 7, 14, 11, 32) and new.offset_min is None
    assert new.utc == datetime(2023, 7, 14, 11, 32, tzinfo=UTC)
    assert apply_shift(stamp("2023-07-14T10:02:00", None), timedelta(hours=1)).utc is None


def test_shift_needs_a_date_and_stays_in_range() -> None:
    with pytest.raises(DateEditError) as e:
        apply_shift(None, timedelta(hours=1))
    assert e.value.reason == "no_date"
    with pytest.raises(DateEditError) as e2:
        apply_shift(stamp("1900-01-01T00:30:00", 0), timedelta(hours=-1))
    assert e2.value.reason == "out_of_range"
    with pytest.raises(DateEditError):
        apply_shift(stamp("2099-12-31T23:30:00", 0), timedelta(hours=1))


def test_zone_keep_wall_clock() -> None:
    cur = stamp("2023-07-14T10:02:00", 0)
    new = apply_zone(cur, Zone(offset_min=330), "wall")
    assert new.local == cur.local and new.offset_min == 330
    assert new.utc == datetime(2023, 7, 14, 4, 32, tzinfo=UTC)


def test_zone_keep_instant_moves_the_wall_clock() -> None:
    cur = stamp("2023-07-14T10:02:00", 0)
    new = apply_zone(cur, Zone(offset_min=330), "instant")
    assert new.local == datetime(2023, 7, 14, 15, 32) and new.utc == cur.utc


def test_zone_keep_instant_with_a_named_zone_resolves_dst_per_photo() -> None:
    winter = apply_zone(stamp("2024-01-15T12:00:00", 0), NYC, "instant")
    summer = apply_zone(stamp("2024-07-15T12:00:00", 0), NYC, "instant")
    assert (winter.local.hour, winter.offset_min) == (7, -300)
    assert (summer.local.hour, summer.offset_min) == (8, -240)
    # Wall clock kept: the offset still differs by season.
    assert apply_zone(stamp("2024-07-15T12:00:00", 0), NYC, "wall").offset_min == -240


def test_zone_keep_instant_needs_a_known_instant() -> None:
    with pytest.raises(DateEditError) as e:
        apply_zone(stamp("2023-07-14T10:02:00", None), Zone(offset_min=60), "instant")
    assert e.value.reason == "unknown_instant"
    # An instant known without a zone (container time) works.
    utc_only = Stamp(datetime(2023, 7, 14, 10, 2), None, datetime(2023, 7, 14, 10, 2, tzinfo=UTC))
    new = apply_zone(utc_only, Zone(offset_min=60), "instant")
    assert new.local == datetime(2023, 7, 14, 11, 2)
