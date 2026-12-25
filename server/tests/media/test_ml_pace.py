"""How fast the worker looks at old photos for smart search and people, with the database and the
bucket as far away as on Cloudflare. The worker loop, the jobs and the decoder are the real ones;
the two models are made up and take about as long as the real ones. Skipped without Postgres (run in
CI, which prints the times, also those of one job at a time)."""

import asyncio
import time
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import peoplekit
import pytest
import tinysearch
from pipelinekit import DistantDatabase, DistantStore, PhotoLibrary, running_worker
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from openphotos.crypto import EncryptedStore, Role
from openphotos.db.models import Asset, AssetVector, Face, MlProgress, StoredObject
from openphotos.ids import uuid7
from openphotos.jobs import runner
from openphotos.ml import faces_embed, features, files, manifest, siglip
from openphotos.ml.manifest import ModelFile
from openphotos.storage.memory import MemoryStore
from openphotos.storage.types import ObjectInfo

pytestmark = pytest.mark.anyio

DATABASE, BUCKET = 0.235, 0.26  # seconds for one round trip, as measured on the live server
SEARCH_MODEL, PEOPLE_MODEL = 0.3, 0.6  # seconds of computing, besides the decoder's
PHOTOS = 10
MAX_ROUND_TRIPS = 36


class Bucket(DistantStore):
    async def head(self, key: str) -> ObjectInfo | None:
        self.requests["head"] += 1
        await asyncio.sleep(self.first_byte)
        return await MemoryStore.head(self, key)


@pytest.fixture
def models(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    async def fetch(file: ModelFile) -> bytes:
        return tinysearch.BY_HASH.get(file.sha256, peoplekit.TINY)

    def detect(*args: Any) -> Any:
        time.sleep(PEOPLE_MODEL)
        return peoplekit.detect(*args)

    pixel_values = siglip.pixel_values

    def slowly(pictures: Any) -> Any:
        time.sleep(SEARCH_MODEL)
        return pixel_values(pictures)

    monkeypatch.setattr(files, "fetch", fetch)
    monkeypatch.setattr(siglip, "pixel_values", slowly)
    monkeypatch.setattr(faces_embed, "detect", detect)
    monkeypatch.setattr(faces_embed, "embed", peoplekit.embed)
    with manifest.using({**peoplekit.models(), "search": tinysearch.MODEL}):
        yield


async def add_photos(library: PhotoLibrary, store: MemoryStore, count: int) -> None:
    """Old photos, whose thumbnail and preview are there."""
    near, picture = MemoryStore(), peoplekit.webp("ann", "ben")
    async with library.sm() as db:
        for _ in range(count):
            asset_id = uuid7()
            db.add(
                Asset(
                    id=asset_id,
                    library_id=library.id,
                    sha256=asset_id.hex * 2,
                    file_name="old.jpg",
                    mime="image/jpeg",
                    kind="photo",
                    bytes=len(picture),
                    uploaded_at=datetime.now(UTC),
                    preview_status="ready",
                )
            )
            await db.flush()
            for role in ("thumb_m", "preview2048"):
                object_id = uuid7()
                key = f"d/ab/{object_id}"
                made = await EncryptedStore(near).put(
                    key,
                    picture,
                    kek=library.kek,
                    role=Role.from_label(role),
                    object_id=object_id,
                    size=len(picture),
                )
                db.add(
                    StoredObject(
                        id=object_id,
                        library_id=library.id,
                        asset_id=asset_id,
                        role=role,
                        key=key,
                        bytes=made.ciphertext_bytes,
                        crypto_header=made.header,
                        plaintext_bytes=len(picture),
                        library_key_version=1,
                    )
                )
        await db.flush()
        store._objects.update(near._objects)
        await features.arm_backfill(db)
        await db.commit()


@dataclass
class Pace:
    seconds: float  # for a photo, like the others
    round_trips: float
    requests: float
    measured: dict[str, float]  # what ``ml_progress`` says


async def look_at_photos(
    sessionmaker: async_sessionmaker[AsyncSession], migrated_url: str, photos: int
) -> Pace:
    library = await PhotoLibrary.create(sessionmaker)
    store = Bucket(first_byte=BUCKET, write=BUCKET, bandwidth=25e6)

    async def all_looked_at(count: int) -> None:
        query = text(
            "SELECT count(*) FILTER (WHERE status = 'succeeded') AS done, "
            "count(*) FILTER (WHERE status = 'dead') AS dead "
            "FROM jobs WHERE stage IN ('embed', 'faces')"
        )
        async with asyncio.timeout(300):
            while True:
                async with library.sm() as db:
                    row = (await db.execute(query)).one()
                assert not row.dead
                if row.done == 2 * count:
                    return
                await asyncio.sleep(0.05)

    async with (
        DistantDatabase(migrated_url, DATABASE) as far,
        running_worker(far.url, store, library.kek, smart_search="on", faces="on"),
    ):
        await add_photos(library, store, 2)  # opens connections and models, which is not counted
        await all_looked_at(2)
        await library.finished("ml-backfill")
        async with library.sm() as db:
            await db.execute(text("DELETE FROM ml_progress"))
            await db.commit()
        trips, asked = far.round_trips, sum(store.requests.values())
        started = time.monotonic()
        await add_photos(library, store, photos)
        await all_looked_at(2 + photos)
        each = (time.monotonic() - started) / photos
        trips = (far.round_trips - trips) / photos
        asked = (sum(store.requests.values()) - asked) / photos
    async with library.sm() as db:
        assert len((await db.scalars(select(AssetVector.asset_id))).all()) == 2 + photos
        assert len((await db.scalars(select(Face.id))).all()) == 2 * (2 + photos)
        rows = (await db.scalars(select(MlProgress))).all()
        measured = {row.feature: row.seconds / row.items_timed for row in rows}
    return Pace(each, trips, asked, measured)


@pytest.mark.parametrize("at_once", [1, runner.QUIET_AT_ONCE])
async def test_old_photos_at_a_distance(
    at_once: int,
    sessionmaker: async_sessionmaker[AsyncSession],
    migrated_url: str,
    models: None,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(runner, "QUIET_AT_ONCE", at_once)
    found = await look_at_photos(sessionmaker, migrated_url, PHOTOS if at_once > 1 else PHOTOS // 2)
    says = {name: round(seconds, 2) for name, seconds in found.measured.items()}
    detail = (
        f"smart search and people, {at_once} at once: {found.seconds:.2f} s for each photo, "
        f"{found.round_trips:.1f} round trips to the database, {found.requests:.1f} bucket "
        f"requests; ml_progress says {says}"
    )
    with capsys.disabled():
        print(f"\n{detail}")
    assert found.round_trips <= MAX_ROUND_TRIPS, detail
    # The waiting alone, one after another, is what several at once must save most of.
    waiting = found.round_trips * DATABASE
    assert found.seconds > 0.9 * waiting if at_once == 1 else found.seconds < 0.7 * waiting, detail
    # What the owner is told is the time that passed, not that of the models.
    assert 0.7 * found.seconds <= sum(says.values()) <= 1.3 * found.seconds, detail
