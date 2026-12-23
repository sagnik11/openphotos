"""Temporary: the numbers of the pull request. Removed before it is merged."""

import asyncio
import time

import pytest
from sitekit import Site
from test_distance_db import Far, Place, fill

pytestmark = pytest.mark.anyio

ASKED = (
    ("GET", "/api/me", {}),
    ("GET", "/api/admin/keys/state", {}),
    ("GET", "/api/uploads", {}),
    ("POST", "/api/facets", {"json": {}}),
    ("GET", "/api/storage/usage", {}),
    ("POST", "/api/timeline/index", {"json": {}}),
    ("POST", "/api/assets/query", {"json": {"limit": 150}}),
)


async def test_measure(site: Site, migrated_url: str, capsys: pytest.CaptureFixture[str]) -> None:
    await site.wizard()
    await fill(site, 450)
    lines = []
    async with Far(site, Place("far", database=0.230), migrated_url).opened() as far:
        for method, path, kw in ASKED:
            await far.ask(method, path, **kw)
            took = []
            for _ in range(3):
                await asyncio.sleep(0.8)
                started = time.monotonic()
                trips, down, _, answer = await far.cost(method, path, **kw)
                took.append(time.monotonic() - started)
            out = answer.headers.get("content-length")
            lines.append(f"| {path} | {trips} | {sorted(took)[1]:.2f} s | {down} | {out} |")
    with capsys.disabled():
        print("\n| route | round trips | median | bytes from the database | bytes sent |")
        print("\n".join(lines))
