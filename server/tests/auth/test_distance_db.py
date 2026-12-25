"""What the library costs when the database, the bucket or the server is far away.

``test_pictures_*`` count round trips and bytes, which is what makes it slow: they hold in every
run. ``test_where_the_server_runs`` compares places for the server with the delays put in, and only
runs when OPENPHOTOS_MEASURE_PLACES is set (it takes some minutes and asserts nothing).
"""

import asyncio
import contextlib
import functools
import hashlib
import os
import shutil
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

import httpx
import numpy as np
import pytest
from pipelinekit import DistantDatabase, DistantStore, slow_start_waits
from sessionkit import cookie
from sitekit import Site
from sqlalchemy import select
from sqlalchemy.engine import make_url

from openphotos.api.main import create_app
from openphotos.auth.csrf import CSRF_HEADER
from openphotos.crypto.ophe import Role
from openphotos.crypto.store import EncryptedStore
from openphotos.db.models import (
    Asset,
    AssetTile,
    Camera,
    Face,
    FaceNotPerson,
    FaceVector,
    Library,
    Person,
    StoredObject,
)
from openphotos.ids import uuid7
from openphotos.keys.keyring import Keyring
from openphotos.keys.sql import SqlKeyRepository
from openphotos.media.pyramid import Pyramid, encode_offsets
from openphotos.ml import manifest, vectors
from openphotos.storage.memory import MemoryStore

pytestmark = pytest.mark.anyio

ROLES = ("original", "thumb256", "thumb_s", "thumb_m", "preview2048")
FIRST_ROWS = 150  # src/store/api.ts
FIRST_SCREEN = 26
TILE = 40_000
MB = 1_000_000


@dataclass
class Pictures:
    thumbs: list[str]
    tiles: list[str]
    original: str


async def fill(site: Site, count: int, *, original: int = 1000) -> Pictures:
    """A library of ``count`` photos as the pipeline leaves them. The newest have real files."""
    app = site.apps[0]
    rows: list[Any] = []
    async with app.state.sessionmaker() as db:
        library = (await db.scalars(select(Library.id).limit(1))).one()
        kek = await app.state.keyring.library_kek(SqlKeyRepository(db), library)
        camera = Camera(library_id=library, make="NIKON CORPORATION", model="NIKON Z 8")
        db.add(camera)
        await db.flush()

        async def stored(asset_id: uuid.UUID, role: str, body: bytes | None) -> StoredObject:
            object_id = uuid7()
            row = StoredObject(
                id=object_id,
                library_id=library,
                asset_id=asset_id,
                role=role,
                key=f"d/{object_id.hex[-2:]}/{object_id}",
                bytes=1000,
                crypto_header=bytes(108),
                plaintext_bytes=1000,
                library_key_version=kek.version,
                format_version=1,
            )
            if body is not None:
                written = await EncryptedStore(site.bucket).put(
                    row.key, body, kek=kek, role=Role.from_label(role), object_id=object_id
                )
                row.bytes, row.crypto_header = written.ciphertext_bytes, written.header
                row.plaintext_bytes = written.plaintext_bytes
            return row

        newest = datetime(2026, 6, 1, 12, 0)
        ids: list[uuid.UUID] = []
        for n in range(count):
            asset_id, taken = uuid7(), newest - timedelta(minutes=7 * n)
            ids.append(asset_id)
            rows.append(
                Asset(
                    id=asset_id,
                    library_id=library,
                    sha256=hashlib.sha256(asset_id.bytes).hexdigest(),
                    file_name=f"DSC_{4000 + n}.JPG",
                    mime="image/jpeg",
                    kind="photo",
                    bytes=24_000_000 + n,
                    width=8256,
                    height=5504,
                    orientation=1,
                    taken_at_local=taken,
                    taken_at_utc=taken.astimezone(),
                    taken_at_source="exif",
                    taken_at_confidence="high",
                    tz_offset_min=330,
                    gps_lat=15.4909,
                    gps_lon=73.8278,
                    gps_alt=12.5,
                    gps_source="exif",
                    camera_id=camera.id,
                    phash=n * 7919,
                    dominant_color=b"\x20\x40\x60",
                    thumbhash=bytes(range(25)),
                    preview_status="ready",
                    preview_source="image",
                )
            )
        db.add_all(rows)
        await db.flush()
        for n, asset_id in enumerate(ids):
            for role in ROLES:
                body = None
                if role == "thumb256" and n < 2 * FIRST_SCREEN:
                    body = os.urandom(30_000)
                if role == "original" and n == 0:
                    body = os.urandom(original)
                rows.append(await stored(asset_id, role, body))
                db.add(rows[-1])
        shape = Pyramid(8256, 5504)
        sizes = [TILE] * shape.count
        pack = await stored(ids[0], "tiles", os.urandom(TILE * shape.count))
        db.add(pack)
        await db.flush()
        db.add(
            AssetTile(
                asset_id=ids[0],
                library_id=library,
                object_id=pack.id,
                width=8256,
                height=5504,
                tile_size=shape.tile_size,
                overlap=shape.overlap,
                format="webp",
                source="image",
                offsets=encode_offsets(sizes),
                version="test",
            )
        )
        await db.commit()
    return Pictures(
        [f"/api/assets/{i}/thumb" for i in ids[: 2 * FIRST_SCREEN]],
        [f"/api/assets/{ids[0]}/tiles/{shape.max_level}/{n % 4}_{n // 4}" for n in range(12)],
        f"/api/assets/{ids[0]}/original",
    )


@dataclass
class Place:
    """Seconds there and back, and bytes a second."""

    name: str
    database: float = 0.0  # from the server
    user: float = 0.0  # from the edge near the user to the server
    first_byte: float = 0.0  # of the bucket, from the server
    write: float = 0.0
    bandwidth: float = float("inf")  # of one connection between the server and the bucket


class Far:
    """The API of ``site`` in a place, asked the way the web app asks."""

    def __init__(self, site: Site, place: Place, url: str) -> None:
        self.site, self.place, self.url = site, place, url

    @contextlib.asynccontextmanager
    async def opened(self, **settings: Any) -> AsyncIterator["Far"]:
        place = self.place
        self.store = DistantStore(
            first_byte=place.first_byte, write=place.write, bandwidth=place.bandwidth
        )
        self.store._objects = self.site.bucket._objects
        async with DistantDatabase(self.url, place.database, slow_start=True) as self.db:
            update = {"database_url": self.db.url, **settings}
            app = create_app(self.site.settings.model_copy(update=update))
            app.state.keyring = Keyring({"OPENPHOTOS_MASTER_KEY": self.site.kit})
            app.state.store = self.store
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="https://testserver", timeout=300
            ) as self.api:
                try:
                    # All connections are open, and the keys are checked, as after a minute of use.
                    await self.ask("GET", "/api/admin/keys/state")
                    await asyncio.gather(*(self.ask("GET", "/api/me") for _ in range(12)))
                    yield self
                finally:
                    await app.state.storage.aclose()
                    await app.state.engine.dispose()

    async def ask(self, method: str, path: str, **kw: Any) -> httpx.Response:
        headers = {CSRF_HEADER: "1", **cookie(self.site.owner)}
        await asyncio.sleep(self.place.user)
        answer = await self.api.request(method, path, headers=headers, **kw)
        assert answer.status_code < 300, answer.text
        if self.place.user:
            await asyncio.sleep(slow_start_waits(answer.num_bytes_downloaded) * self.place.user)
        return answer

    async def cost(self, method: str, path: str, **kw: Any) -> tuple[int, int, int, httpx.Response]:
        """Round trips to the database, bytes from it, and bucket requests."""
        self.db.round_trips = self.db.bytes_down = 0
        self.db.statements.clear()
        self.store.requests.clear()
        answer = await self.ask(method, path, **kw)
        return self.db.round_trips, self.db.bytes_down, sum(self.store.requests.values()), answer


INDEX = ("POST", "/api/timeline/index")
ROWS = ("POST", "/api/assets/query")
ROWS_BODY = {"limit": FIRST_ROWS}


async def test_pictures_and_their_rows_ask_little_of_the_database(
    site: Site, migrated_url: str, capsys: pytest.CaptureFixture[str]
) -> None:
    """Who the user is, and one statement: 0.46 s with the database 230 ms away. A thumbnail took
    five round trips, and a screen of them shares ten connections. The bytes count too: a
    connection that was idle sends 14 KB, waits for the first answer, sends 29 KB, and so on."""
    await site.wizard()
    pictures = await fill(site, 200)
    async with Far(site, Place("here"), migrated_url).opened(upload_part_size_bytes=PART) as far:
        await far.ask("GET", pictures.thumbs[1])  # the library's key is known from here on
        video = os.urandom(PART + 1)
        upload = await _start_upload(far, video)
        seen: dict[str, tuple[int, int, int]] = {}
        for name, limit, asked in (
            ("index", (2, 20_500, 0), (*INDEX, {"json": {}})),
            ("rows", (2, 101_000, 0), (*ROWS, {"json": ROWS_BODY})),
            ("thumbnail", (2, 6_000, 1), ("GET", pictures.thumbs[0], {})),
            ("tile", (2, 6_000, 1), ("GET", pictures.tiles[0], {})),
            ("original", (2, 6_000, 1), ("GET", pictures.original, {})),
            # Who, which upload, and giving the connection back; then the part, before and after.
            ("part", (7, 6_000, 1), ("PUT", f"{upload}/parts/1", {"content": video[:PART]})),
        ):
            method, path, kw = asked
            *cost, answer = await far.cost(method, path, **kw)
            seen[name] = (cost[0], cost[1], cost[2])
            detail = "\n".join(f"{n:4d}  {t}" for t, n in far.db.statements.most_common())
            assert all(c <= most for c, most in zip(cost, limit, strict=True)), (
                f"{name}: {cost}, at most {limit}\n{detail}"
            )
            assert answer.content
    with capsys.disabled():
        print("\nround trips, bytes from the database, bucket requests:", seen)


async def test_suggestions_take_three_round_trips(
    site: Site, migrated_url: str, capsys: pytest.CaptureFixture[str]
) -> None:
    """Who the user is, then two statements. They took ten, which is three seconds with the
    database 235 ms away."""
    await site.wizard()
    app = site.apps[0]
    model = manifest.model("people").model
    async with app.state.sessionmaker() as db:
        library = (await db.scalars(select(Library.id).limit(1))).one()
        sealer = await vectors.sealer(app.state.keyring, SqlKeyRepository(db), library)
        ann, ben = uuid7(), uuid7()
        db.add_all(
            [Person(id=ann, library_id=library, name="Ann"), Person(id=ben, library_id=library)]
        )
        await db.flush()
        faces = [uuid7() for _ in range(9)]
        for n, face in enumerate(faces):
            asset, vector = uuid7(), np.zeros(128)
            if n < 8:  # four photos of Ann, and four of somebody else
                vector[[n // 4, 20 + n]] = 1, 0.4
            else:
                vector[[0, 9]] = 0.52, 0.85  # somebody a little like her
            db.add(
                Asset(
                    id=asset,
                    library_id=library,
                    sha256=asset.hex * 2,
                    file_name="a.jpg",
                    mime="image/jpeg",
                    kind="photo",
                    bytes=1,
                    preview_status="ready",
                )
            )
            await db.flush()
            db.add(
                Face(
                    id=face,
                    library_id=library,
                    asset_id=asset,
                    person_id=[ann, ben, None][n // 4],
                    assigned_by="auto" if n < 8 else None,
                    box=[0.1, 0.1, 0.2, 0.2],
                    score=0.9,
                    quality=0.8,
                )
            )
            await db.flush()
            sealed = sealer.seal(
                vectors.pack(vector), kind=vectors.VectorKind.FACE, row_id=face, model=model
            )
            db.add(FaceVector(face_id=face, library_id=library, model=model, vector_enc=sealed))
        db.add(FaceNotPerson(face_id=faces[-1], person_id=ben, library_id=library))
        await db.commit()
    async with Far(site, Place("here", database=0.02), migrated_url).opened(faces="on") as far:
        await far.ask("GET", "/api/people/suggestions")  # the library's key is known from here on
        trips, _, _, answer = await far.cost("GET", "/api/people/suggestions")
        detail = "\n".join(f"{n:4d}  {t}" for t, n in far.db.statements.most_common())
    (one,) = answer.json()["items"]
    assert (one["kind"], one["face"]["id"], one["person"]["name"]) == (
        "face",
        str(faces[-1]),
        "Ann",
    )
    assert one["person"]["count"] == 4
    assert trips <= 3, f"{trips} round trips\n{detail}"
    with capsys.disabled():
        print(f"\nsuggestions: {trips} round trips")


# --- Places ---------------------------------------------------------------------------------------

# The owner's case: a user in India, the database in Virginia. The times from the server to the
# database and to the user are measured (230 ms one way or the other); those of the bucket are what
# R2 needs from nearby, plus the same way when the server is not near the bucket.
NEAR = {"first_byte": 0.06, "write": 0.15, "bandwidth": 50 * MB}
AWAY = {"first_byte": 0.29, "write": 0.38, "bandwidth": 12 * MB}
PLACES = (
    Place("near the user (today)", database=0.230, user=0.0, **NEAR),
    Place("Virginia, bucket near the user", database=0.002, user=0.230, **AWAY),
    Place("Oregon, bucket near the user", database=0.065, user=0.230, **AWAY),
    Place("Virginia, bucket there too", database=0.002, user=0.230, **NEAR),
)
UPLINK = 12 * MB  # a home connection of 100 Mbit/s
VIDEO = 96 * 1024 * 1024
PART = 8 * 1024 * 1024


async def _timed(work: Awaitable[Any]) -> float:
    started = time.monotonic()
    await work
    return time.monotonic() - started


async def _screen(far: Far, paths: list[str]) -> float:
    started = time.monotonic()
    first: list[float] = []

    async def one(path: str) -> None:
        await far.ask("GET", path)
        first.append(time.monotonic() - started)

    await asyncio.gather(*(one(path) for path in paths))
    return min(first)


async def _start_upload(far: Far, data: bytes) -> str:
    body = {
        "fileName": f"{uuid7()}.mp4",
        "mime": "video/mp4",
        "size": len(data),
        "sha256": hashlib.sha256(data).hexdigest(),
    }
    answer = (await far.ask("POST", "/api/uploads", json=body)).json()
    return f"/api/uploads/{answer['upload']['id']}"


async def _upload(far: Far, data: bytes, at_once: int) -> None:
    upload = await _start_upload(far, data)
    uplink, places = asyncio.Lock(), asyncio.Semaphore(at_once)

    async def part(n: int) -> None:
        async with places:
            chunk = data[n * PART : (n + 1) * PART]
            for _ in range(8):  # the parts share the line
                async with uplink:
                    await asyncio.sleep(len(chunk) / 8 / UPLINK)
            await far.ask("PUT", f"{upload}/parts/{n + 1}", content=chunk)

    await asyncio.gather(*(part(n) for n in range(-(-len(data) // PART))))
    await far.ask("POST", f"{upload}/complete")


async def _dump(url: str) -> None:
    pg = make_url(url)
    tool = os.environ.get("OPENPHOTOS_PG_DUMP_PATH", "pg_dump")
    for major in ("18", "17", "16"):
        if shutil.which(tool.replace("{major}", major)):
            tool = tool.replace("{major}", major)
            break
    process = await asyncio.create_subprocess_exec(
        tool, "--format=custom", "--no-password", "-h", str(pg.host), "-p", str(pg.port),
        "-U", str(pg.username), str(pg.database),
        env={**os.environ, "PGPASSWORD": str(pg.password)},
        stdout=asyncio.subprocess.DEVNULL,
    )  # fmt: skip
    assert await process.wait() == 0


@pytest.mark.skipif(not os.environ.get("OPENPHOTOS_MEASURE_PLACES"), reason="only measures")
async def test_where_the_server_runs(
    site: Site, migrated_url: str, capsys: pytest.CaptureFixture[str]
) -> None:
    await site.wizard()
    pictures = await fill(site, 450, original=12 * MB)
    table: dict[str, list[str]] = {}

    async def note(name: str, work: Callable[[], Awaitable[Any]], times: int = 3) -> None:
        found: list[float] = []
        for _ in range(times):
            await asyncio.sleep(0.6)  # someone comes back: the connections have been idle
            found.append(await _timed(work()))
        found.sort()
        table.setdefault(name, []).append(f"{found[len(found) // 2]:.2f}")

    for place in PLACES:
        async with Far(site, place, migrated_url).opened(
            upload_part_size_bytes=PART, upload_max_file_bytes=1 << 30
        ) as far:

            async def opens(far: Far = far) -> None:
                await asyncio.gather(far.ask(*INDEX, json={}), far.ask(*ROWS, json=ROWS_BODY))
                await _screen(far, pictures.thumbs[:FIRST_SCREEN])

            await note("index", lambda: far.ask(*INDEX, json={}))
            await note("first 150 rows", lambda: far.ask(*ROWS, json=ROWS_BODY))
            _, size, _, rows = await far.cost(*ROWS, json=ROWS_BODY)
            table.setdefault("  their bytes from the database", []).append(str(size))
            table.setdefault("  their bytes to the user", []).append(str(rows.num_bytes_downloaded))
            await note("one thumbnail", lambda: far.ask("GET", pictures.thumbs[0]))
            await note("a screen of 26 thumbnails", lambda: _screen(far, pictures.thumbs[:26]))
            await asyncio.sleep(0.6)
            first = await _screen(far, pictures.thumbs[:26])
            table.setdefault("  the first of them", []).append(f"{first:.2f}")
            await note("index and rows, then the screen", opens)
            await note("one tile", lambda: far.ask("GET", pictures.tiles[0]))
            await note("12 tiles", lambda: _screen(far, pictures.tiles))
            await note("original, 12 MB", lambda: far.ask("GET", pictures.original))
            for at_once in (3, 6, 10):
                data = os.urandom(VIDEO)
                before = far.db.round_trips
                upload = functools.partial(_upload, far, data, at_once)
                await note(f"video of 100 MB, {at_once} parts at once", upload, 1)
                trips = far.db.round_trips - before
            table.setdefault("  its round trips to the database", []).append(str(trips))
            before = far.db.round_trips
            await note("pg_dump", lambda: _dump(far.db.url), 1)
            table.setdefault("  its round trips", []).append(str(far.db.round_trips - before))
            assert isinstance(far.store, MemoryStore)
    with capsys.disabled():
        print("\n" + " | ".join(["", *(p.name for p in PLACES)]))
        for name, cells in table.items():
            print(" | ".join([name, *cells]))
