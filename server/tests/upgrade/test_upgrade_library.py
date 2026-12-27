"""An existing library, upgraded: a database of an earlier version, filled with what it could hold
then, goes to the newest version with the real command, and nothing of it is lost.

``library/<version>.sql`` adds what came with that version to the library of the version before.
How to extend it with a new migration: server/README.md, "Adding a migration".
"""

import asyncio
import base64
import json
import logging
import re
import struct
import subprocess
import time
import uuid
from collections import Counter
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import psycopg
import pytest
import sqlalchemy as sa
from alembic.script import ScriptDirectory
from pydantic import SecretStr
from sessionkit import SECRET, sign
from sitekit import Bucket, Site, originals
from sqlalchemy.engine import make_url

from openphotos import cli
from openphotos.api.keygate import run_key_checks
from openphotos.backups import service as backups
from openphotos.backups.pg import PgTools
from openphotos.config import Settings
from openphotos.crypto import Expect, Role, decrypt_object
from openphotos.db.models import (
    AssetText,
    AssetVector,
    StoredObject,
    SuggestedWord,
    Tag,
    TagRefusal,
)
from openphotos.keys.sql import SqlKeyRepository
from openphotos.ml import photo_text, vectors
from openphotos.storage import runtime
from openphotos.storage.connection import Credentials, StorageSettings
from openphotos.storage.factory import StorageConfigError
from pgkit import SERVER_DIR, Databases, finish, upgrade_process

pytestmark = pytest.mark.anyio

HERE = Path(__file__).resolve().parent
GUIDE = 'server/README.md, "Adding a migration"'

#: What a migration took away or rewrote on purpose: "table" or "table.column". See the guide.
GIVEN_UP: frozenset[str] = frozenset()
#: Columns that are empty in every row of the library, with a reason each.
LEFT_EMPTY: frozenset[str] = frozenset()

_script = ScriptDirectory(str(SERVER_DIR / "migrations"))
VERSIONS = [r.revision for r in _script.walk_revisions()][::-1]
HEAD = VERSIONS[-1]
FILES = sorted(p.stem for p in (HERE / "library").glob("*.sql"))
#: Before shared albums, before places, before smart albums, then each version from the first that
#: ran with photos people care about.
STARTS = ["0015", "0020", "0026", *(v for v in FILES if v >= "0027")]


def _id(n: str) -> str:
    return f"00000000-0000-7000-8000-000000000{n}"


BEACH, DINNER, CLIP, BLURRED, SCAN = (_id(n) for n in ("101", "102", "103", "104", "107"))
DSC_JPG, DSC_NEF, GARDEN, MEMBERS_SCAN = (_id(n) for n in ("105", "106", "108", "109"))
TRIP, GARDEN_ALBUM = _id("201"), _id("202")
OWNER = sign("ownerownerownerownerownerowner01", SECRET)
MEMBER = sign("membermembermembermembermember02", SECRET)


# --- The library --------------------------------------------------------------------------------


def test_every_migration_comes_with_what_it_adds() -> None:
    missing = [v for v in VERSIONS if v > "0027" and v not in FILES]
    assert not missing, (
        f"Migration {missing[0]} has no tests/upgrade/library/{missing[0]}.sql. Write what a "
        f"library holds that was not possible before it. See {GUIDE}."
    )
    assert set(FILES) <= set(VERSIONS), "a file in tests/upgrade/library is for no migration"
    assert "### Adding a migration" in (SERVER_DIR / "README.md").read_text("utf-8")


class Libraries:
    """The library at each version in ``STARTS``, made once and copied for each test."""

    def __init__(self) -> None:
        self.databases: Databases | None = None
        self._at: dict[str, str] = {}

    def at(self, admin_url: str, version: str) -> str:
        """The URL of a filled database. To be copied, not used."""
        if self.databases is None:
            self.databases = Databases(admin_url)
            current = self.databases.empty()
            for step in FILES:
                self.databases.migrate(current, step)
                _load(current, step)
                if step in STARTS:
                    self._at[step] = self.databases.empty(like=current)
        return self._at[version]


def _load(url: str, version: str) -> None:
    dsn = make_url(url).set(drivername="postgresql").render_as_string(hide_password=False)
    statements = (HERE / "library" / f"{version}.sql").read_bytes()
    with psycopg.connect(dsn) as conn:
        try:
            conn.execute(statements)
            conn.commit()
        except psycopg.Error as exc:
            raise AssertionError(f"library/{version}.sql: {exc}") from exc


@pytest.fixture(scope="session")
def libraries() -> Iterator[Libraries]:
    made = Libraries()
    yield made
    if made.databases is not None:
        made.databases.drop()


def filled(libraries: Libraries, databases: Databases, version: str) -> str:
    return databases.empty(like=libraries.at(databases.admin_url, version))


Rows = dict[str, list[dict[str, Any]]]


def rows_of(url: str) -> Rows:
    """Every row of every table, as text the database itself makes of it."""
    engine = sa.create_engine(url, poolclass=sa.NullPool)
    with engine.connect() as conn:
        tables = sorted(set(sa.inspect(conn).get_table_names()) - {"alembic_version"})
        read = {t: conn.execute(sa.text(f'SELECT to_jsonb(t) FROM "{t}" t')) for t in tables}  # noqa: S608
        return {t: [row[0] for row in rows] for t, rows in read.items()}


def version_of(url: str) -> str:
    engine = sa.create_engine(url, poolclass=sa.NullPool)
    with engine.connect() as conn:
        return str(conn.scalar(sa.text("SELECT version_num FROM alembic_version")))


def assert_nothing_lost(before: Rows, after: Rows) -> None:
    for table, rows in before.items():
        if table in GIVEN_UP:
            continue
        kept = [c for c in rows[0] if f"{table}.{c}" not in GIVEN_UP] if rows else []

        def as_before(row: dict[str, Any], columns: list[str] = kept) -> str:
            return json.dumps({c: row.get(c, "no such column") for c in columns}, sort_keys=True)

        lost = Counter(map(as_before, rows)) - Counter(map(as_before, after.get(table, [])))
        assert not lost, f"{table}: lost or changed by the upgrade: {list(lost)}. See {GUIDE}."


def test_the_library_uses_every_table_and_column(
    libraries: Libraries, databases: Databases
) -> None:
    url = filled(libraries, databases, FILES[-1])
    engine = sa.create_engine(url, poolclass=sa.NullPool)
    rows = rows_of(url)
    empty = [table for table in rows if not rows[table]]
    with engine.connect() as conn:
        for table in set(rows) - set(empty):
            names = [c["name"] for c in sa.inspect(conn).get_columns(table)]
            unused = [n for n in names if all(row[n] is None for row in rows[table])]
            empty += [f"{table}.{n}" for n in unused]
    assert set(empty) == LEFT_EMPTY, (
        f"The test library holds nothing in these, so an upgrade could lose them unseen. Fill "
        f"them in the file of the migration that adds them. See {GUIDE}."
    )


# --- The app on it ------------------------------------------------------------------------------


class Kept(Site):
    """A server on a database that exists already, with the bucket and the kit it came with."""

    def __init__(self, url: str, bucket: Bucket, kit: str) -> None:
        self.settings = Settings(
            database_url=url,
            log_format="console",
            environment="test",
            auth_secret=SecretStr(SECRET),
        )
        self.bucket, self.kit, self.owner = bucket, kit, OWNER
        self.apps, self.clients = [], []

    async def get(self, path: str, who: str = OWNER, **query: str) -> Any:
        answer = await self.call("GET", path, who, params=query)
        assert answer.status_code == 200, f"{path}: {answer.text}"
        return answer.json()

    async def file(self, asset: str, variant: str, who: str = OWNER) -> bytes:
        answer = await self.call("GET", f"/api/assets/{asset}/{variant}", who)
        assert answer.status_code == 200, f"{asset}/{variant}: {answer.text}"
        return answer.content

    async def index(self, who: str = OWNER, **query: Any) -> list[str]:
        """The ids in the timeline index (server/README.md, "Timeline index")."""
        answer = await self.call("POST", "/api/timeline/index", who, json=query)
        assert answer.status_code == 200, answer.text
        magic, _, _, count = struct.unpack_from("<4sHHI", answer.content)
        assert magic == b"OPTL"
        ids = answer.content[32 : 32 + 16 * count]
        return [str(uuid.UUID(bytes=ids[i : i + 16])) for i in range(0, len(ids), 16)]


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture
async def bucket() -> Bucket:
    made = Bucket()
    for file in ("bucket.json", "bucket-0028.json"):
        for key, data in json.loads((HERE / file).read_text())["objects"].items():
            await made.put(key, base64.b64decode(data))
    return made


@pytest.fixture
def kit() -> str:
    return json.loads((HERE / "bucket.json").read_text())["kit"]


@pytest.fixture
def connected(bucket: Bucket, monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    """What the server connects to buckets with. Every bucket is ``bucket``."""
    used: list[Any] = []

    def connect(settings: StorageSettings, credentials: Credentials | None) -> Bucket:
        assert credentials is not None
        secret = credentials.secret_access_key
        assert secret is not None
        used.append((settings.bucket, settings.prefix, secret.get_secret_value()))
        return bucket

    def none_in_environment(_settings: Settings) -> None:
        raise StorageConfigError("no bucket in the environment")

    monkeypatch.setattr(runtime, "create_store", none_in_environment)
    monkeypatch.setattr(runtime, "build_store", connect)
    return used


@asynccontextmanager
async def started(url: str, bucket: Bucket, kit: str) -> AsyncIterator[Kept]:
    site = Kept(url, bucket, kit)
    site.process()
    try:
        await run_key_checks(site.apps[0])
        yield site
    finally:
        await site.aclose()


async def check_app(url: str, bucket: Bucket, kit: str, connected: list[Any], start: str) -> None:
    """Both people see and open what they put there, in a library that was at ``start``."""
    async with started(url, bucket, kit) as site:
        await check_start(site, connected)
        await check_library(site, start)
        await check_sharing(site, start)
        await check_changes(site)


async def check_start(site: Kept, connected: list[Any]) -> None:
    keys = await site.get("/api/admin/keys")
    assert keys["status"] == "ready"
    # The worker's look at the key copies in the bucket: each one is there and opens.
    await site.worker_check()
    assert (await site.copies())["state"] == "ok"
    storage = await site.get("/api/admin/storage")
    assert (storage["source"], storage["report"]["overall"]) == ("database", "ok")
    assert storage["heldFiles"] is storage["trashHold"] is storage["bringBack"] is None
    await site.file(BEACH, "original")
    assert connected and set(connected) == {("photos", "home/", "example-secret")}


async def check_library(site: Kept, start: str) -> None:
    def photo(row: dict[str, Any]) -> tuple[Any, ...]:
        at = row["location"] and (row["location"]["lat"], row["location"]["lon"])
        return row["fileName"], row["takenAt"]["local"], row["favorite"], at

    edited = (43.2965, 5.3698) if start >= "0024" else None
    mine = (await site.get("/api/assets"))["items"]
    assert [photo(row) for row in mine] == [
        ("scan.jpg", None, False, None),  # not read yet: where its upload is
        ("DSC_7.JPG", "2024-07-01T08:00:00", False, None),
        ("clip.mp4", "2024-06-16T10:00:00", False, None),
        ("beach.jpg", "2024-06-15T14:03:00", True, (48.8584, 2.2945)),
        ("dinner.jpg", "2019-08-03T18:30:00", False, edited),
    ]
    by_name = {row["fileName"]: row for row in mine}
    assert by_name["DSC_7.JPG"]["pair"]["id"] == DSC_NEF
    assert (by_name["clip.mp4"]["durationMs"], by_name["clip.mp4"]["videoStatus"]) == (
        12500,
        "ready",
    )
    dinner = by_name["dinner.jpg"]
    assert dinner["takenAt"]["source"] == "user"
    if start >= "0020":
        assert dinner["takenAtOriginal"]["local"] == "2024-06-15T19:30:00"
    theirs = (await site.get("/api/assets", MEMBER))["items"]
    assert [photo(row) for row in theirs] == [
        ("garden.jpg", "2025-05-01T12:00:00", True, (52.52, 13.405)),
        ("scan.jpg", "2001-01-01T00:00:00", False, None),
    ]
    assert await site.index() == [row["id"] for row in mine]
    assert await site.index(MEMBER) == [row["id"] for row in theirs]
    trash = await site.get("/api/trash")
    assert [row["fileName"] for row in trash["items"]] == ["blurred.jpg"]

    # Every original, the ones in the trash and in both libraries too, and what was made of them.
    files = {BEACH: "beach.jpg", DINNER: "dinner.jpg", CLIP: "clip.mp4", BLURRED: "blurred.jpg"}
    files |= {SCAN: "scan.jpg", DSC_JPG: "DSC_7.JPG", DSC_NEF: "DSC_7.NEF"}
    for asset, name in files.items():
        assert await site.file(asset, "original") == f"original of {name}".encode()
    for asset, name in {GARDEN: "garden.jpg", MEMBERS_SCAN: "scan.jpg"}.items():
        assert await site.file(asset, "original", MEMBER) == f"original of {name}".encode()
    hidden = await site.call("GET", f"/api/assets/{SCAN}/original", MEMBER)
    assert hidden.status_code == 404
    assert await site.file(BEACH, "thumb") == b"thumbnail of beach.jpg"
    assert await site.file(CLIP, "poster") == b"poster of clip.mp4"
    assert await site.file(CLIP, "video") == b"smaller copy of clip.mp4"
    # Without the database too: with the recovery kit alone.
    everyone = {*files.values(), "garden.jpg"}
    recovered = await originals(site.bucket, site.kit)
    assert recovered == {f"original of {name}".encode() for name in everyone}

    beach = await site.get(f"/api/assets/{BEACH}")
    assert beach["metadata"]["cameraModel"] == "Z 6"
    if start >= "0021":
        assert beach["place"]["customName"] == "Old home"
        assert [p["name"] for p in beach["personalPlaces"]] == ["The tower"]
    if start >= "0027":
        (smart,) = await site.get("/api/smart-albums")
        assert (smart["name"], smart["missingAlbums"]) == ("Best of the trip", [])
        assert await site.index(**smart["filter"], sort=smart["sort"]) == [BEACH]
    if start >= "0028":
        await check_vectors(site)
    if start >= "0030":
        tags = (await site.get("/api/tags"))["items"]
        assert [(t["name"], t["count"]) for t in tags] == [
            ("100%", 0),
            ("Strand, süd", 1),
            ("To print", 3),
        ]
        to_print = tags[-1]["id"]
        assert set(await site.index(tagIds=[to_print])) == {BEACH, CLIP, DSC_JPG}
        assert [t["name"] for t in (await site.get("/api/tags", MEMBER))["items"]] == ["to print"]
        assert await site.get(f"/api/assets/{BEACH}/tags", MEMBER) == {"items": []}
    if start >= "0032":
        (app,) = (await site.get("/api/agents"))["connections"]
        assert (app["name"], app["site"], app["known"]) == ("Claude", "claude.ai", True)
        assert app["lastUsedAt"] is not None
        (theirs,) = (await site.get("/api/agents", MEMBER))["connections"]
        assert (theirs["permissions"], theirs["lastUsedAt"]) == (["photos.read"], None)
    if start >= "0031":
        await check_texts(site)
    if start >= "0033":
        await check_suggested(site)


async def check_suggested(site: Kept) -> None:
    """What was said about suggested tags."""
    async with site.apps[0].state.sessionmaker() as db:
        said = await db.execute(sa.select(TagRefusal.asset_id, TagRefusal.word))
        assert (uuid.UUID(DINNER), "sea") in said.tuples().all()
        words = await db.execute(sa.select(SuggestedWord.word, SuggestedWord.off, Tag.name)
                                 .outerjoin(Tag, Tag.id == SuggestedWord.tag_id))  # fmt: skip
        assert set(words.tuples()) == {("sea", False, "Strand, süd"), ("snow", True, None)}


async def check_texts(site: Kept) -> None:
    """What was read in a photo still opens. After a restore it is read again."""
    state = site.apps[0].state
    async with state.sessionmaker() as db:
        rows = (await db.scalars(sa.select(AssetText).order_by(AssetText.seq))).all()
        if rows:
            assert [str(row.asset_id) for row in rows] == [DINNER, BEACH]
            ids = [row.asset_id for row in rows]
            found = await photo_text.texts_of(db, state.keyring, rows[0].library_id, ids)
            assert found == {uuid.UUID(DINNER): "Trattoria Müller\nTisch 12"}


async def check_vectors(site: Kept) -> None:
    """The sealed vectors that are there still open, and so does the face picture."""
    state = site.apps[0].state
    async with state.sessionmaker() as db:
        rows = (await db.scalars(sa.select(AssetVector).order_by(AssetVector.seq))).all()
        if rows:  # not after a restore
            sealer = await vectors.sealer(
                state.keyring, SqlKeyRepository(db), rows[0].library_id, [rows[0].vector_enc]
            )
            opened = [
                sealer.open(
                    row.vector_enc,
                    kind=vectors.VectorKind.ASSET,
                    row_id=row.asset_id,
                    model=row.model,
                    part=row.part,
                )
                for row in rows
            ]
            assert opened == [struct.pack("<2e", *v) for v in ((0.6, 0.8), (1, 0), (0, 1))]
        crop = (await db.scalars(sa.select(StoredObject).filter_by(role="facecrop"))).one()
        kek = await state.keyring.library_kek(SqlKeyRepository(db), crop.library_id)
    data = b"".join([chunk async for chunk in await site.bucket.get(crop.key)])
    expect = Expect.for_kek(kek, role=Role.FACECROP, object_id=crop.id)
    assert decrypt_object(data, kek, expect) == b"face in beach.jpg"


async def check_sharing(site: Kept, start: str) -> None:
    shared = start >= "0016"
    (trip,) = await site.get("/api/albums")
    assert (trip["name"], trip["coverAssetId"]) == ("Müller's trip", BEACH)
    assert (trip["count"], trip["sharedWith"]) == ((4, 2) if shared else (3, 0))
    (garden,) = await site.get("/api/albums", MEMBER)
    assert (garden["id"], garden["name"], garden["count"]) == (GARDEN_ALBUM, "Garden", 1)

    in_order = [CLIP, BEACH, DINNER] if start >= "0022" else [BEACH, DINNER, CLIP]
    in_order += [GARDEN] if shared else []
    assert await site.index(albumIds=[TRIP], sort="album") == in_order
    offered = await site.get("/api/shared-albums", MEMBER)
    if not shared:
        assert offered == []
        return
    (seen,) = offered
    assert (seen["id"], seen["role"], seen["ownerName"]) == (TRIP, "contributor", "Olga Owner")
    assert await site.index(MEMBER, albumIds=[TRIP], sort="album") == in_order
    assert await site.file(BEACH, "thumb", MEMBER) == b"thumbnail of beach.jpg"
    if start >= "0023":  # the owner lets the member have the locations, so files go out as they are
        assert await site.file(DINNER, "original", MEMBER) == b"original of dinner.jpg"
    invited = await site.get(f"/api/albums/{TRIP}/shares")
    assert [(s["email"], s["status"]) for s in invited] == [
        ("member@example.test", "active"),
        ("friend@example.test", "pending"),
    ]
    # The shared library is off, and nobody who was a member before it may see it unasked.
    library = await site.get("/api/admin/shared-library")
    assert (library["on"], library["locations"]) == (False, False)
    access = {m["email"]: m["access"] for m in library["members"]}
    assert access["owner@example.test"] == "all"
    assert access["member@example.test"] == ("all" if start >= "0034" else "albums")


async def check_changes(site: Kept) -> None:
    """The change feed holds the library, and goes on where it was."""
    feed = await site.get("/api/changes", since="0")
    assert {a["id"] for a in feed["assets"]} >= {BEACH, DINNER, CLIP, SCAN, DSC_JPG}
    assert BLURRED in feed["removedAssets"] and [a["id"] for a in feed["albums"]] == [TRIP]
    put = await site.call("PUT", f"/api/assets/{DINNER}/favorite")
    assert put.status_code in (200, 204), put.text
    news = await site.get("/api/changes", since=feed["next"])
    assert [(a["id"], a["favorite"]) for a in news["assets"]] == [(DINNER, True)]
    assert int(news["next"]) > int(feed["next"])


@pytest.mark.parametrize("start", STARTS)
async def test_an_upgrade_keeps_the_library(
    start: str,
    libraries: Libraries,
    databases: Databases,
    bucket: Bucket,
    kit: str,
    connected: list[Any],
    caplog: pytest.LogCaptureFixture,
) -> None:
    url = filled(libraries, databases, start)
    before = rows_of(url)
    finish(await asyncio.to_thread(upgrade_process, url))
    assert version_of(url) == HEAD
    assert_nothing_lost(before, rows_of(url))
    with caplog.at_level(logging.WARNING):
        await check_app(url, bucket, kit, connected, start)
    assert [r.getMessage() for r in caplog.records if r.name.startswith("openphotos")] == []


#: Backups have these without their rows, since these versions: vectors and texts are made again
#: from the photos, and a merge can be undone for a minute only.
REMADE = {
    "asset_vectors": "0028",
    "face_vectors": "0028",
    "people_merges": "0029",
    "asset_texts": "0031",
}


@pytest.mark.parametrize(
    "start", ["0015", "0027", "0028", "0029", "0030", "0031", "0032", "0033", "0034"]
)
async def test_a_backup_of_an_older_version_is_upgraded_after_the_restore(
    start: str,
    libraries: Libraries,
    databases: Databases,
    bucket: Bucket,
    kit: str,
    connected: list[Any],
    pg_tools: PgTools,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """docs/deploy-cloudflare.md, section 22: restore, then ``alembic upgrade head``."""
    old = filled(libraries, databases, start)
    before = rows_of(old)
    async with started(old, bucket, kit) as site:
        app = site.apps[0]
        async with app.state.sessionmaker() as db:
            await backups.create_backup(
                app.state.keyring, SqlKeyRepository(db), bucket, database_url=old, tools=pg_tools
            )

    target = databases.empty()
    (tmp_path / "url").write_text(target)
    (tmp_path / "kit").write_text(kit)
    (tmp_path / "kit").chmod(0o600)
    monkeypatch.setattr(cli, "create_store", lambda _settings: bucket)
    done = await cli.backup_restore(
        Settings(database_url="postgresql+psycopg://gone.invalid/x"),
        backup_id=None,
        database_url_file=tmp_path / "url",
        key_file=tmp_path / "kit",
    )
    assert done == cli.EXIT_OK
    assert version_of(target) == start
    finish(await asyncio.to_thread(upgrade_process, target))
    assert version_of(target) == HEAD
    after = rows_of(target)
    # The backup noted itself in the settings, and so did the restore.
    del before["settings"]
    for table, since in REMADE.items():
        assert after[table] == [] and bool(before.pop(table, [])) is (start >= since)
    assert_nothing_lost(before, after)
    await check_app(target, bucket, kit, connected, start)


# --- Upgrades that do not go smoothly -----------------------------------------------------------


class Busy:
    """Somebody who reads a table in a long transaction, as a backup does."""

    def __init__(self, url: str, table: str) -> None:
        self.engine = sa.create_engine(url, poolclass=sa.NullPool)
        self.reader = self.engine.connect()
        self.reader.execute(sa.text(f'LOCK TABLE "{table}" IN ACCESS SHARE MODE'))

    def ask(self, sql: str) -> Any:
        with self.engine.connect() as conn:
            conn.execute(sa.text("SET LOCAL statement_timeout = '5s'"))
            return conn.scalar(sa.text(sql))

    def until(self, waiting: bool, proc: subprocess.Popen[bytes]) -> None:
        """Until the upgrade waits for a table, or does not any more."""
        end = time.monotonic() + 60
        while time.monotonic() < end:
            assert proc.poll() is None, proc.stdout and proc.stdout.read().decode()
            sql = (
                "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() "
                "AND wait_event_type = 'Lock'"
            )
            if bool(self.ask(sql)) is waiting:
                return
            time.sleep(0.05)
        raise AssertionError(f"the upgrade never {'waited' if waiting else 'stopped waiting'}")

    def alone(self) -> None:
        """Until nobody else is connected."""
        sql = (
            "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() "
            "AND pid <> pg_backend_pid() AND backend_type = 'client backend'"
        )
        end = time.monotonic() + 60
        while self.ask(sql):
            assert time.monotonic() < end, "the connection of the upgrade is still there"
            time.sleep(0.05)


def test_an_interrupted_upgrade_leaves_the_old_version(
    libraries: Libraries, databases: Databases
) -> None:
    """Killed in the middle: some migrations have run, one is at work, the rest is to come."""
    url = filled(libraries, databases, "0020")
    before = rows_of(url)
    busy = Busy(url, "asset_metadata")  # 0024 changes it
    proc = upgrade_process(url)
    try:
        busy.until(True, proc)
    finally:
        proc.kill()
        proc.communicate()
        busy.reader.close()
    busy.alone()
    assert version_of(url) == "0020"
    assert rows_of(url) == before
    finish(upgrade_process(url))
    assert version_of(url) == HEAD
    assert_nothing_lost(before, rows_of(url))


def test_the_site_goes_on_while_an_upgrade_waits_for_a_table(
    libraries: Libraries, databases: Databases
) -> None:
    """An ALTER TABLE that waits stops all who come after it, so it must give up soon. It is
    tried again until the table is free."""
    url = filled(libraries, databases, "0020")
    before = rows_of(url)
    busy = Busy(url, "assets")  # 0021 changes it
    proc = upgrade_process(url, "-x", "lock_timeout=1s")
    try:
        busy.until(True, proc)
        busy.until(False, proc)
        assert busy.ask("SELECT count(*) FROM assets") == len(before["assets"])
        assert busy.ask("SELECT version_num FROM alembic_version") == "0020"
    except BaseException:
        proc.kill()
        proc.communicate()
        raise
    finally:
        busy.reader.close()
    out = finish(proc)
    assert re.search(r"Nothing was changed. Trying again \(2 of \d+\)", out)
    assert version_of(url) == HEAD
    assert_nothing_lost(before, rows_of(url))


def test_two_upgrades_at_once(libraries: Libraries, databases: Databases) -> None:
    url = filled(libraries, databases, "0020")
    before = rows_of(url)
    for proc in [upgrade_process(url) for _ in range(2)]:
        finish(proc)
    assert version_of(url) == HEAD
    assert_nothing_lost(before, rows_of(url))
