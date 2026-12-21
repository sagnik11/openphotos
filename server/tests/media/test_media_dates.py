"""Capture-date resolution: the priority chain, time zones, file names and bogus dates."""

from datetime import UTC, datetime, timedelta

import pytest

from openphotos.media.dates import (
    Confidence,
    DateCandidates,
    DateSource,
    Stamp,
    date_from_filename,
    infer_offset,
    parse_exif_datetime,
    parse_iso_datetime,
    parse_offset,
    resolve_capture_date,
)

UPLOADED = datetime(2024, 6, 1, 12, 0, tzinfo=UTC)
MTIME = datetime(2022, 3, 4, 5, 6, 7, tzinfo=UTC)


def dt(y: int, mo: int, d: int, h: int = 0, mi: int = 0, s: int = 0, us: int = 0) -> datetime:
    return datetime(y, mo, d, h, mi, s, us)


def resolve(
    candidates: DateCandidates | None = None,
    *,
    name: str | None = "photo.jpg",
    mtime: datetime | None = None,
    uploaded: datetime = UPLOADED,
    tz_lookup=None,
):
    return resolve_capture_date(
        candidates or DateCandidates(),
        file_name=name,
        client_modified_at=mtime,
        uploaded_at=uploaded,
        tz_lookup=tz_lookup,
    )


# --- parsing ----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("+05:30", 330),
        ("-08:00", -480),
        ("+0530", 330),
        ("Z", 0),
        ("+00:00", 0),
        ("+14:00", 840),
        ("-12:00", -720),
        ("+15:00", None),
        ("-13:00", None),
        ("+05:75", None),
        ("", None),
        ("   :  ", None),
        (None, None),
        ("garbage", None),
    ],
)
def test_parse_offset(text: str | None, expected: int | None) -> None:
    assert parse_offset(text) == expected


@pytest.mark.parametrize(
    "text",
    [
        None,
        "",
        "    :  :     :  :  ",
        "0000:00:00 00:00:00",
        "2023:13:45 25:61:61",
        "2023:02:30 10:00:00",
        "not a date",
    ],
)
def test_exif_datetime_rejects_blank_and_impossible(text: str | None) -> None:
    assert parse_exif_datetime(text) is None


def test_exif_datetime_subsecond_and_offset() -> None:
    stamp = parse_exif_datetime("2023:12:24 18:15:00\x00", "25", "+05:30")
    assert stamp == Stamp(dt(2023, 12, 24, 18, 15, 0, 250000), 330)
    assert parse_exif_datetime("2023-12-24 18:15:00") == Stamp(dt(2023, 12, 24, 18, 15, 0))


def test_iso_datetime_needs_a_time() -> None:
    assert parse_iso_datetime("2023-12-24T18:15:00+05:30") == Stamp(dt(2023, 12, 24, 18, 15), 330)
    assert parse_iso_datetime("2023-12-24T18:15:00.5Z") == Stamp(
        dt(2023, 12, 24, 18, 15, 0, 500000), 0
    )
    assert parse_iso_datetime("2023-12-24") is None


# --- the chain --------------------------------------------------------------------------------


def test_exif_original_with_offset_is_high_confidence() -> None:
    result = resolve(DateCandidates(exif_original=Stamp(dt(2023, 12, 24, 18, 15), 330)))
    assert result.source is DateSource.EXIF
    assert result.confidence is Confidence.HIGH
    assert result.taken_at_local == dt(2023, 12, 24, 18, 15)
    assert result.tz_offset_min == 330
    assert result.taken_at_utc == datetime(2023, 12, 24, 12, 45, tzinfo=UTC)


def test_exif_original_without_offset_keeps_local_time_and_no_utc() -> None:
    result = resolve(DateCandidates(exif_original=Stamp(dt(2023, 12, 24, 18, 15))))
    assert result.source is DateSource.EXIF_NO_TZ
    assert result.confidence is Confidence.MEDIUM
    assert result.tz_offset_min is None
    assert result.taken_at_utc is None
    assert result.taken_at_local == dt(2023, 12, 24, 18, 15)


def test_offset_is_inferred_from_gps_time() -> None:
    cand = DateCandidates(
        exif_original=Stamp(dt(2023, 12, 24, 18, 15, 0)),
        gps_utc=datetime(2023, 12, 24, 12, 44, 40, tzinfo=UTC),  # 20 s drift
    )
    result = resolve(cand)
    assert result.source is DateSource.EXIF
    assert result.tz_offset_min == 330
    assert result.taken_at_utc == datetime(2023, 12, 24, 12, 45, tzinfo=UTC)
    assert result.confidence is Confidence.HIGH


def test_gps_difference_that_is_not_a_zone_is_not_used() -> None:
    cand = DateCandidates(
        exif_original=Stamp(dt(2023, 12, 24, 18, 7)),
        gps_utc=datetime(2023, 12, 24, 12, 45, tzinfo=UTC),  # 5h22m: nobody lives there
    )
    result = resolve(cand)
    assert result.source is DateSource.EXIF_NO_TZ
    assert result.tz_offset_min is None


def test_tz_lookup_hook_supplies_the_offset() -> None:
    cand = DateCandidates(
        exif_original=Stamp(dt(2023, 12, 24, 18, 15)), gps_position=(15.49, 73.83)
    )
    result = resolve(cand, tz_lookup=lambda lat, lon, local: 330)
    assert (result.source, result.tz_offset_min) == (DateSource.EXIF, 330)


def test_failing_tz_lookup_does_not_lose_the_date() -> None:
    def boom(lat: float, lon: float, local: datetime) -> int:
        raise RuntimeError("data file missing")

    cand = DateCandidates(exif_original=Stamp(dt(2023, 12, 24, 18, 15)), gps_position=(1.0, 2.0))
    assert resolve(cand, tz_lookup=boom).source is DateSource.EXIF_NO_TZ


def test_infer_offset_bounds() -> None:
    gps = datetime(2023, 1, 1, 0, 0, tzinfo=UTC)
    assert infer_offset(dt(2023, 1, 1, 14, 0), gps, None, None) == 840
    assert infer_offset(dt(2023, 1, 1, 15, 0), gps, None, None) is None
    assert infer_offset(dt(2022, 12, 31, 12, 0), gps, None, None) == -720
    assert infer_offset(dt(2022, 12, 31, 11, 0), gps, None, None) is None


def test_fallback_to_other_exif_dates() -> None:
    cand = DateCandidates(exif_digitized=Stamp(dt(2021, 5, 6, 7, 8, 9), 60))
    result = resolve(cand)
    assert result.source is DateSource.EXIF_OTHER
    assert result.taken_at_utc == datetime(2021, 5, 6, 6, 8, 9, tzinfo=UTC)
    cand = DateCandidates(exif_modified=Stamp(dt(2021, 5, 6, 7, 8, 9)))
    assert resolve(cand).source is DateSource.EXIF_OTHER


def test_original_beats_digitized_beats_modified_beats_xmp() -> None:
    all_dates: dict[str, Stamp] = dict(
        exif_original=Stamp(dt(2020, 1, 1, 1, 1, 1)),
        exif_digitized=Stamp(dt(2020, 2, 2, 2, 2, 2)),
        exif_modified=Stamp(dt(2020, 3, 3, 3, 3, 3)),
        xmp=Stamp(dt(2020, 4, 4, 4, 4, 4)),
        iptc=Stamp(dt(2020, 5, 5, 5, 5, 5)),
    )
    order = []
    for drop in (None, "exif_original", "exif_digitized", "exif_modified", "xmp"):
        if drop:
            all_dates.pop(drop)
        candidates = DateCandidates(**all_dates)  # pyright: ignore[reportArgumentType]
        order.append(resolve(candidates).taken_at_local.month)
    assert order == [1, 2, 3, 4, 5]


def test_xmp_and_iptc_sources() -> None:
    assert resolve(DateCandidates(xmp=Stamp(dt(2020, 4, 4, 4, 4, 4)))).source is DateSource.XMP
    result = resolve(DateCandidates(iptc=Stamp(dt(2020, 5, 5, 5, 5, 5), 120)))
    assert result.source is DateSource.IPTC
    assert result.confidence is Confidence.MEDIUM


def test_video_creation_time_is_utc_with_unknown_zone() -> None:
    created = datetime(2023, 12, 24, 12, 45, tzinfo=UTC)
    result = resolve(DateCandidates(container_utc=created), name="MOV_0001.mov")
    assert result.source is DateSource.VIDEO_META
    assert result.taken_at_utc == created
    assert result.taken_at_local == dt(2023, 12, 24, 12, 45)  # the UTC wall clock
    assert result.tz_offset_min is None
    assert result.confidence is Confidence.MEDIUM


def test_apple_local_creation_date_wins_over_container_utc() -> None:
    cand = DateCandidates(
        container_local=Stamp(dt(2023, 12, 24, 18, 15), 330),
        container_utc=datetime(2023, 12, 24, 12, 45, tzinfo=UTC),
    )
    result = resolve(cand)
    assert result.source is DateSource.VIDEO_META
    assert result.taken_at_local == dt(2023, 12, 24, 18, 15)
    assert result.tz_offset_min == 330
    assert result.confidence is Confidence.HIGH


def test_gps_time_is_next() -> None:
    gps = datetime(2023, 12, 24, 12, 45, tzinfo=UTC)
    result = resolve(DateCandidates(gps_utc=gps), name="DSC_0001.jpg", mtime=MTIME)
    assert result.source is DateSource.GPS
    assert result.taken_at_utc == gps


def test_filename_then_mtime_then_upload() -> None:
    assert resolve(name="IMG_20231224_181500.jpg", mtime=MTIME).source is DateSource.FILENAME
    by_mtime = resolve(name="DSC_0001.jpg", mtime=MTIME)
    assert by_mtime.source is DateSource.FILE_MTIME
    assert by_mtime.taken_at_utc == MTIME
    assert by_mtime.confidence is Confidence.LOW
    last = resolve(name="DSC_0001.jpg")
    assert last.source is DateSource.UPLOAD_TIME
    assert last.taken_at_utc == UPLOADED
    assert last.taken_at_local == UPLOADED.replace(tzinfo=None)


# --- bogus dates ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "bogus",
    [
        dt(1970, 1, 1, 0, 0, 0),
        dt(1970, 1, 1, 5, 30, 0),
        dt(1980, 1, 1, 0, 0, 0),
        dt(2000, 1, 1, 0, 0, 0),
        dt(2000, 1, 1, 0, 0, 37),
        dt(1904, 1, 1, 0, 0, 0),
        dt(1601, 1, 1, 0, 0, 0),
        dt(1850, 6, 1, 0, 0, 0),
        dt(2024, 6, 3, 12, 0, 1),  # more than a day after the upload
        dt(2031, 1, 1, 0, 0, 0),
    ],
)
def test_bogus_exif_dates_are_skipped_with_a_reason(bogus: datetime) -> None:
    result = resolve(DateCandidates(exif_original=Stamp(bogus)), name="IMG_20230102_030405.jpg")
    assert result.source is DateSource.FILENAME
    assert result.rejected
    assert result.rejected[0][0] == "exif DateTimeOriginal"


def test_a_bogus_primary_falls_through_to_a_good_secondary() -> None:
    cand = DateCandidates(
        exif_original=Stamp(dt(2000, 1, 1, 0, 0, 5)),
        exif_digitized=Stamp(dt(2019, 7, 8, 9, 10, 11)),
    )
    result = resolve(cand)
    assert result.source is DateSource.EXIF_OTHER
    assert result.taken_at_local == dt(2019, 7, 8, 9, 10, 11)


def test_one_day_ahead_is_tolerated() -> None:
    ok = resolve(DateCandidates(exif_original=Stamp(dt(2024, 6, 2, 11, 59))))
    assert ok.source is DateSource.EXIF_NO_TZ


def test_bogus_container_gps_and_mtime_are_skipped() -> None:
    epoch = datetime(1970, 1, 1, tzinfo=UTC)
    result = resolve(
        DateCandidates(container_utc=datetime(1904, 1, 1, tzinfo=UTC), gps_utc=epoch),
        name="clip.mp4",
        mtime=epoch,
    )
    assert result.source is DateSource.UPLOAD_TIME
    assert {label for label, _ in result.rejected} == {
        "container creation_time",
        "gps time",
        "file mtime",
    }


def test_film_scan_dates_are_kept_with_low_confidence() -> None:
    result = resolve(DateCandidates(exif_original=Stamp(dt(1985, 7, 14, 10, 0, 0), 0)))
    assert result.source is DateSource.EXIF
    assert result.taken_at_local.year == 1985
    assert result.confidence is Confidence.LOW


def test_naive_upload_time_is_taken_as_utc() -> None:
    result = resolve(name="x.jpg", uploaded=datetime(2024, 6, 1, 12, 0))
    assert result.taken_at_utc == UPLOADED


# --- file names -------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "expected", "is_utc"),
    [
        ("IMG_20231224_181500.jpg", dt(2023, 12, 24, 18, 15, 0), False),
        ("IMG_20231224_181500_1.jpg", dt(2023, 12, 24, 18, 15, 0), False),
        ("VID_20231224_181500.mp4", dt(2023, 12, 24, 18, 15, 0), False),
        ("PXL_20231224_181500123.jpg", dt(2023, 12, 24, 18, 15, 0, 123000), True),
        ("PXL_20231224_181500123.MP.jpg", dt(2023, 12, 24, 18, 15, 0, 123000), True),
        ("Screenshot_2023-12-24-18-15-00.png", dt(2023, 12, 24, 18, 15, 0), False),
        ("Screenshot_20231224-181500.png", dt(2023, 12, 24, 18, 15, 0), False),
        ("Screenshot 2023-12-24 at 18.15.00.png", dt(2023, 12, 24, 18, 15, 0), False),
        ("Screen Shot 2023-12-24 at 6.15.00 PM.png", dt(2023, 12, 24, 6, 15, 0), False),
        ("20231224_181500.jpg", dt(2023, 12, 24, 18, 15, 0), False),
        ("2023-12-24 18.15.00.jpg", dt(2023, 12, 24, 18, 15, 0), False),
        ("Photo 2023-12-24 18.15.00 (2).jpg", dt(2023, 12, 24, 18, 15, 0), False),
        ("signal-2023-12-24-181500.jpg", dt(2023, 12, 24, 18, 15, 0), False),
        ("IMG-20231224-WA0007.jpg", dt(2023, 12, 24, 12, 0, 0), False),
        ("1703441700000.jpg", dt(2023, 12, 24, 18, 15, 0), True),
        ("1703441700.jpg", dt(2023, 12, 24, 18, 15, 0), True),
        ("C:\\Users\\me\\Pictures\\IMG_20231224_181500.jpg", dt(2023, 12, 24, 18, 15, 0), False),
        ("DSC_0001.jpg", None, False),
        ("DSC01234.ARW", None, False),
        ("IMG_1234.HEIC", None, False),
        ("IMG_9999_99.jpg", None, False),
        ("IMG_20231324_181500.jpg", None, False),  # month 13
        ("IMG_20231224_256100.jpg", None, False),  # minute 61
        ("12345678901234567890.jpg", None, False),
        ("", None, False),
        (None, None, False),
    ],
)
def test_filename_patterns(name: str | None, expected: datetime | None, is_utc: bool) -> None:
    got = date_from_filename(name)
    if expected is None:
        assert got is None
    else:
        assert got is not None
        assert (got.local, got.is_utc) == (expected, is_utc)


def test_whatsapp_has_no_time_and_low_confidence() -> None:
    result = resolve(name="IMG-20231224-WA0007.jpg")
    assert result.source is DateSource.FILENAME
    assert result.confidence is Confidence.LOW
    assert result.taken_at_local == dt(2023, 12, 24, 12, 0)


def test_pixel_names_are_utc_instants() -> None:
    result = resolve(name="PXL_20231224_181500123.jpg")
    assert result.taken_at_utc == datetime(2023, 12, 24, 18, 15, 0, 123000, tzinfo=UTC)
    assert result.tz_offset_min is None
    assert result.confidence is Confidence.LOW


def test_local_filename_date_has_no_utc() -> None:
    result = resolve(name="IMG_20231224_181500.jpg")
    assert result.taken_at_utc is None
    assert result.confidence is Confidence.MEDIUM


def test_implausible_filename_dates_fall_through() -> None:
    result = resolve(name="IMG_19700101_000000.jpg", mtime=MTIME)
    assert result.source is DateSource.FILE_MTIME
    assert resolve(name="IMG_20990101_000000.jpg", mtime=MTIME).source is DateSource.FILE_MTIME


def test_identical_timestamps_resolve_identically_and_subseconds_survive() -> None:
    a = resolve(DateCandidates(exif_original=parse_exif_datetime("2023:12:24 18:15:00", "100")))
    b = resolve(DateCandidates(exif_original=parse_exif_datetime("2023:12:24 18:15:00", "200")))
    c = resolve(DateCandidates(exif_original=parse_exif_datetime("2023:12:24 18:15:00", "100")))
    assert a == c
    assert b.taken_at_local - a.taken_at_local == timedelta(milliseconds=100)
