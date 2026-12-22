"""What one photo costs the worker, counted over the whole pipeline: upload to deep-zoom tiles.

The database can be 230 ms away (containers on Cloudflare, Postgres in one region), and then the
number of round trips decides how fast an upload shows up, not the CPU. Before they were counted, a
photo took 154 of them and the worker got through four photos a minute. The limits here are a
little above what the pipeline needs. When one fails, look at the statements it prints, and run
``pipelinekit.py`` for the times, before raising it. Skipped without Postgres (run in CI).
"""

import asyncio

import pytest
import sqlalchemy as sa
from pipelinekit import DistantDatabase, DistantStore, PhotoLibrary, photo, running_worker
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

pytestmark = pytest.mark.anyio

PHOTOS = 6
# Per photo. It takes 41 to 48, depending on the timing: a preview that is left to a job of its own
# costs 8, and claims that fall together cost one. The worst case is a little over 50.
MAX_ROUND_TRIPS = 58
MAX_BUCKET_REQUESTS = 9
STAGES = ("thumb", "metadata", "place", "tiles")


async def test_a_photo_takes_few_round_trips(
    sessionmaker: async_sessionmaker[AsyncSession], migrated_url: str
) -> None:
    library = await PhotoLibrary.create(sessionmaker)
    store = DistantStore()
    data = photo(1, 4400, 3000)  # large enough for deep zoom
    async with (
        DistantDatabase(migrated_url, 0.02) as far,
        running_worker(far.url, store, library.kek),
    ):
        for _ in range(PHOTOS):  # opens the connections, which costs some, and is not counted
            await library.upload(store, data)
        await asyncio.wait_for(library.finished(), 120)
        far.round_trips = 0
        far.statements.clear()
        store.requests.clear()
        for _ in range(PHOTOS):
            await library.upload(store, data)
        await asyncio.wait_for(library.finished(), 120)
        trips, asked = far.round_trips / PHOTOS, sum(store.requests.values()) / PHOTOS
    async with library.sm() as db:
        for stage in STAGES:
            done = await db.scalar(
                sa.text("SELECT count(*) FROM jobs WHERE status = 'succeeded' AND stage = :stage"),
                {"stage": stage},
            )
            assert done == 2 * PHOTOS, stage
    detail = "\n".join(f"{n:4d}  {text}" for text, n in far.statements.most_common(30))
    assert trips <= MAX_ROUND_TRIPS, f"{trips:.1f} round trips per photo:\n{detail}"
    assert asked <= MAX_BUCKET_REQUESTS, f"{asked:.1f} per photo: {store.requests}"
