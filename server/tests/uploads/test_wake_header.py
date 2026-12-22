"""With a worker that sleeps, the response to the request that finishes an upload tells the edge to
start it (``openphotos.jobs.wake``)."""

import httpx
import pytest
from uploadkit import PART, complete, create, payload, send_all, start

from openphotos.config import Settings
from openphotos.jobs.wake import WAKE_HEADER

pytestmark = pytest.mark.anyio


@pytest.fixture
def settings(migrated_url: str) -> Settings:
    return Settings(
        database_url=migrated_url,
        log_format="console",
        environment="test",
        upload_part_size_bytes=PART,
        worker_sleep="on",
    )


async def test_only_the_finished_upload_wakes_the_worker(api: httpx.AsyncClient) -> None:
    data = payload(PART + 10, seed=9)
    upload = await start(api, data)
    await send_all(api, upload["id"], data)
    status = await api.get(f"/api/uploads/{upload['id']}")
    assert WAKE_HEADER not in status.headers
    done = await complete(api, upload["id"])
    assert done.status_code == 200, done.text
    assert done.headers[WAKE_HEADER] == "1"


async def test_starting_an_upload_only_queues_a_job_for_later(api: httpx.AsyncClient) -> None:
    created = await create(api, payload(100, seed=4))
    assert created.status_code < 300, created.text
    assert WAKE_HEADER not in created.headers
