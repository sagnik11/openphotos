"""RAW+JPEG pairing: the name rule is plain Python; the linking needs Postgres (skipped without)."""

import uuid
from datetime import UTC, datetime, timedelta

import anyio
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from openphotos.db.models import Asset
from openphotos.ids import uuid7
from openphotos.media.pairing import link_pair, stem_of

pytestmark = pytest.mark.anyio
SM = async_sessionmaker[AsyncSession]
TAKEN = datetime(2024, 6, 1, 12, 30, 45)


@pytest.mark.parametrize(
    ("name", "stem"),
    [
        ("IMG_0042.CR3", "img_0042"),
        ("img_0042.jpg", "img_0042"),
        ("DCIM/100CANON/IMG_0042.JPG", "img_0042"),
        ("C:\\photos\\IMG_0042.JPG", "img_0042"),
        ("noext", "noext"),
        ("a.b.nef", "a.b"),
    ],
)
def test_stem_ignores_case_directory_and_extension(name: str, stem: str) -> None:
    assert stem_of(name) == stem


async def _add(
    sm: SM,
    library_id: uuid.UUID,
    name: str,
    *,
    raw: bool = False,
    mime: str = "image/jpeg",
    taken: datetime | None = TAKEN,
    source: str | None = "exif",
    trashed: bool = False,
) -> uuid.UUID:
    asset_id = uuid7()
    async with sm() as db:
        db.add(
            Asset(
                id=asset_id,
                library_id=library_id,
                sha256=asset_id.hex + uuid7().hex[:32],
                file_name=name,
                mime="image/x-canon-cr3" if raw else mime,
                kind="photo",
                is_raw=raw,
                bytes=10,
                taken_at_local=taken,
                taken_at_source=source,
                trashed_at=datetime.now(UTC) if trashed else None,
            )
        )
        await db.commit()
    return asset_id


async def _link(sm: SM, asset_id: uuid.UUID) -> Asset | None:
    async with sm() as db:
        asset = (await db.execute(select(Asset).where(Asset.id == asset_id))).scalar_one()
        partner = await link_pair(db, asset)
        await db.commit()
        return partner


async def _paired_with(sm: SM, asset_id: uuid.UUID) -> uuid.UUID | None:
    async with sm() as db:
        return (
            await db.execute(select(Asset.paired_with).where(Asset.id == asset_id))
        ).scalar_one()


async def test_raw_and_jpeg_of_one_shot_are_linked_both_ways(
    sessionmaker: SM, library_id: uuid.UUID
) -> None:
    raw = await _add(sessionmaker, library_id, "IMG_0042.CR3", raw=True)
    jpg = await _add(sessionmaker, library_id, "img_0042.JPG", taken=TAKEN + timedelta(seconds=1))
    partner = await _link(sessionmaker, jpg)  # whichever finishes its metadata second links
    assert partner is not None and partner.id == raw
    assert await _paired_with(sessionmaker, raw) == jpg
    assert await _paired_with(sessionmaker, jpg) == raw


async def test_two_files_finishing_their_metadata_together_are_still_linked(
    sessionmaker: SM, library_id: uuid.UUID
) -> None:
    """An upload sends both files at once: each metadata job writes its capture time and looks for
    the other before either commits. The advisory lock makes the second wait and see the first."""
    raw = await _add(sessionmaker, library_id, "DSC_0100.NEF", raw=True, taken=None, source=None)
    jpg = await _add(sessionmaker, library_id, "DSC_0100.JPG", taken=None, source=None)
    both_written = anyio.Event()
    written = 0

    async def metadata(asset_id: uuid.UUID) -> None:
        nonlocal written
        async with sessionmaker() as db:
            asset = (await db.execute(select(Asset).where(Asset.id == asset_id))).scalar_one()
            asset.taken_at_local, asset.taken_at_source = TAKEN, "exif"
            await db.flush()
            written += 1
            if written == 2:
                both_written.set()
            await both_written.wait()  # both capture times written, neither committed
            await link_pair(db, asset)
            await anyio.sleep(0.05)  # the job runner commits a moment later
            await db.commit()

    with anyio.fail_after(10):
        async with anyio.create_task_group() as tg:
            tg.start_soon(metadata, raw)
            tg.start_soon(metadata, jpg)
    assert await _paired_with(sessionmaker, raw) == jpg
    assert await _paired_with(sessionmaker, jpg) == raw


async def test_it_works_from_the_raw_side_too(sessionmaker: SM, library_id: uuid.UUID) -> None:
    jpg = await _add(sessionmaker, library_id, "IMG_1.JPG")
    raw = await _add(sessionmaker, library_id, "IMG_1.CR3", raw=True)
    assert (await _link(sessionmaker, raw)) is not None
    assert await _paired_with(sessionmaker, jpg) == raw


async def test_heif_counts_as_the_display_file(sessionmaker: SM, library_id: uuid.UUID) -> None:
    heic = await _add(sessionmaker, library_id, "IMG_2.HIF", mime="image/heif")
    raw = await _add(sessionmaker, library_id, "IMG_2.CR3", raw=True)
    assert (await _link(sessionmaker, raw)) is not None
    assert await _paired_with(sessionmaker, raw) == heic


@pytest.mark.parametrize(
    "other",
    [
        {"name": "IMG_9.JPG", "taken": TAKEN + timedelta(seconds=30)},  # a different moment
        {"name": "IMG_8.JPG"},  # a different name
        {"name": "IMG_7.JPG", "source": "filename"},  # no real capture time
        {"name": "IMG_7.JPG", "taken": None, "source": None},
        {"name": "IMG_7.JPG", "trashed": True},
        {"name": "IMG_7.PNG", "mime": "image/png"},  # not a camera JPEG
    ],
)
async def test_non_matches_stay_separate(
    sessionmaker: SM, library_id: uuid.UUID, other: dict[str, object]
) -> None:
    raw = await _add(sessionmaker, library_id, "IMG_7.CR3", raw=True)
    await _add(sessionmaker, library_id, **other)  # type: ignore[arg-type]
    assert await _link(sessionmaker, raw) is None
    assert await _paired_with(sessionmaker, raw) is None


async def test_two_candidates_are_ambiguous_and_two_raws_never_pair(
    sessionmaker: SM, library_id: uuid.UUID
) -> None:
    raw = await _add(sessionmaker, library_id, "IMG_5.CR3", raw=True)
    await _add(sessionmaker, library_id, "IMG_5.JPG")
    await _add(sessionmaker, library_id, "img_5.jpeg")
    assert await _link(sessionmaker, raw) is None  # which JPEG? leave both alone
    other_raw = await _add(sessionmaker, library_id, "IMG_6.CR3", raw=True)
    second_raw = await _add(sessionmaker, library_id, "IMG_6.DNG", raw=True)
    assert await _link(sessionmaker, other_raw) is None
    assert await _paired_with(sessionmaker, second_raw) is None


async def test_an_already_paired_asset_is_left_alone(
    sessionmaker: SM, library_id: uuid.UUID
) -> None:
    raw = await _add(sessionmaker, library_id, "IMG_3.CR3", raw=True)
    first = await _add(sessionmaker, library_id, "IMG_3.JPG")
    assert (await _link(sessionmaker, first)) is not None
    second = await _add(sessionmaker, library_id, "IMG_3.JPG")  # an export of the same shot
    assert await _link(sessionmaker, second) is None
    assert await _paired_with(sessionmaker, raw) == first


async def test_other_libraries_are_never_paired(sessionmaker: SM, library_id: uuid.UUID) -> None:
    from openphotos.db.models import Library, User

    async with sessionmaker() as db:
        user = User(email="b@example.test", display_name="B", role="member")
        db.add(user)
        await db.flush()
        library = Library(owner_id=user.id, name="Other")
        db.add(library)
        await db.commit()
        other = library.id
    raw = await _add(sessionmaker, library_id, "IMG_4.CR3", raw=True)
    await _add(sessionmaker, other, "IMG_4.JPG")
    assert await _link(sessionmaker, raw) is None


async def test_a_percent_or_underscore_in_a_name_is_not_a_wildcard(
    sessionmaker: SM, library_id: uuid.UUID
) -> None:
    raw = await _add(sessionmaker, library_id, "A_B.CR3", raw=True)
    await _add(sessionmaker, library_id, "AXB.JPG")  # "_" must not match any character
    assert await _link(sessionmaker, raw) is None
