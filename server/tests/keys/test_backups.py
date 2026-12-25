"""Encrypted database backups with fake pg_dump/pg_restore and in-memory or file stores."""

import asyncio
import copy
import json
import sys
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import timedelta
from pathlib import Path

import pytest
from fake_pg import CANARY, dump_bytes
from keyharness import MemoryHarness
from keykit import Env, answers_for, setup_and_confirm

from openphotos import cli
from openphotos.backups import service as backups
from openphotos.backups.health import BackupHealth, backup_health
from openphotos.backups.pg import (
    Connection,
    PgToolError,
    PgTools,
    PgUnusable,
    Server,
    connection_for,
    stop,
)
from openphotos.config import Settings
from openphotos.crypto.keks import KekKind
from openphotos.crypto.master import MasterKey
from openphotos.crypto.ophe import HEADER_LEN, Header, Role
from openphotos.crypto.sealed import seal_secret, storage_credentials_name
from openphotos.keys import lifecycle
from openphotos.keys.keyring import Keyring
from openphotos.keys.repo import (
    S_BACKUP_LAST_SUCCESS,
    S_MASTER_KEY_ID,
    BackupRow,
    KeyRepository,
    MemoryKeyRepository,
    utcnow,
)
from openphotos.storage.file import FileStore
from openphotos.storage.memory import MemoryStore
from openphotos.storage.protocol import ObjectStore

pytestmark = pytest.mark.anyio

FAKE = str(Path(__file__).with_name("fake_pg.py"))
TOOLS = PgTools((sys.executable, FAKE, "dump"), (sys.executable, FAKE, "restore"))
SOURCE_URL = "postgresql+psycopg://openphotos:s3cret-db-password@db.internal:5432/openphotos"


class MemoryTarget:
    """A restore target whose database, after pg_restore, holds ``seed`` (what the dump had)."""

    def __init__(self, seed: MemoryKeyRepository | None, *, empty: bool = True) -> None:
        self.connection = Connection({"PGDATABASE": "restored", "PGPASSWORD": "pw"}, "restored")
        self.empty = empty
        self.seed = seed
        self.repos: list[MemoryKeyRepository] = []

    async def is_empty(self) -> bool:
        return self.empty

    @asynccontextmanager
    async def repo(self) -> AsyncIterator[KeyRepository]:
        repo = MemoryKeyRepository()
        if self.seed is not None:
            repo._committed = copy.deepcopy(self.seed.committed)
        self.repos.append(repo)
        yield repo


class Instance:
    def __init__(self, env: Env, store: ObjectStore, tmp: Path) -> None:
        self.env = env
        self.store = store
        self.tmp = tmp
        self.h = MemoryHarness()
        self.keyring = Keyring(env.mapping)
        self.environ = {
            "FAKE_PG_RECORD": str(tmp / "record"),
            "FAKE_PG_OUT": str(tmp / "restored.bin"),
            "OPENPHOTOS_MASTER_KEY": "must-not-reach-the-child",
            "PGPASSWORD": "stray-inherited-password",
            "PATH": "",
        }
        import os

        for name in ("SYSTEMROOT", "SystemRoot", "PATH", "TEMP", "TMP"):
            if name in os.environ:
                self.environ[name] = os.environ[name]

    async def build(self) -> "Instance":
        self.library_id = await self.h.add_library()
        await self.keyring.check(self.h.repo)
        self.issued = await setup_and_confirm(self.keyring, self.h.repo, store=self.store)
        return self

    async def backup(self, **kwargs: object) -> BackupRow:
        return await backups.create_backup(
            self.keyring,
            self.h.repo,
            self.store,
            database_url=SOURCE_URL,
            tools=TOOLS,
            environ=self.environ,
            **kwargs,  # type: ignore[arg-type]
        )

    def record(self, mode: str) -> dict[str, object]:
        return json.loads((self.tmp / f"record.{mode}.json").read_text())

    async def restore(self, target: MemoryTarget, kit: str, **kwargs: object):
        return await backups.restore_backup(
            self.store,
            MasterKey.from_kit(kit),
            target,
            tools=TOOLS,
            keyring_environ=self.env.mapping,
            environ=self.environ,
            **kwargs,  # type: ignore[arg-type]
        )


@pytest.fixture
async def inst(env: Env, store: MemoryStore, tmp_path: Path) -> Instance:
    return await Instance(env, store, tmp_path).build()


async def _object_bytes(store: ObjectStore, key: str) -> bytes:
    return b"".join([piece async for piece in await store.get(key)])


async def test_backup_is_encrypted_under_the_system_key(inst: Instance) -> None:
    row = await inst.backup()
    assert row.key == f"backups/{row.id}"
    assert row.plaintext_bytes == len(dump_bytes())
    assert row.kind == "weekly"  # the first one
    stored = await _object_bytes(inst.store, row.key)
    assert len(stored) == row.bytes
    assert stored[:4] == b"OPHE"
    header = Header.parse(stored[:HEADER_LEN])
    assert stored[:HEADER_LEN] == row.crypto_header
    assert header.role is Role.DB_BACKUP
    assert header.kek_kind is KekKind.SYSTEM
    assert header.owner_id == inst.issued.instance_id
    assert header.object_id == row.id
    assert await inst.h.setting(S_BACKUP_LAST_SUCCESS) is not None
    assert "backup.created" in await inst.h.audit_actions()
    [listed] = await inst.h.repo.list_backups()
    assert listed.id == row.id


async def test_no_plaintext_in_backup_objects(inst: Instance) -> None:
    await inst.backup()
    plaintext = dump_bytes()
    assert isinstance(inst.store, MemoryStore)
    for key, (data, _info) in inst.store._objects.items():
        if not key.startswith("backups/"):
            continue
        assert CANARY not in data
        assert b"PGDMP" not in data
        assert b"alice@example.test" not in data
        assert b"\x00" * 32 not in data[HEADER_LEN:]
        windows = {plaintext[i : i + 32] for i in range(0, len(plaintext) - 32, 7)}
        assert not any(data[i : i + 32] in windows for i in range(0, len(data) - 32))


async def test_no_plaintext_on_disk_with_a_file_store(env: Env, tmp_path: Path) -> None:
    root = tmp_path / "bucket"
    inst = await Instance(env, FileStore(root), tmp_path).build()
    await inst.backup()
    files = [p for p in root.rglob("*") if p.is_file()]
    assert files
    for path in files:
        data = path.read_bytes()
        assert CANARY not in data and b"PGDMP" not in data
        assert inst.issued.kit.encode() not in data


async def test_pg_dump_gets_no_secrets_on_its_command_line(inst: Instance) -> None:
    await inst.backup()
    record = inst.record("dump")
    argv = record["argv"]
    assert isinstance(argv, list)
    assert argv[:2] == ["--format=custom", "--no-password"]
    assert all(a.startswith("--exclude-table-data=") for a in argv[2:])
    assert "s3cret-db-password" not in " ".join(argv)
    assert record["pgpassword"] == "s3cret-db-password"  # from the URL, not the inherited one
    assert record["pgdatabase"] == "openphotos"
    assert record["openphotos_env"] == []


async def test_failed_dump_leaves_no_backup(inst: Instance) -> None:
    inst.environ["FAKE_PG_MODE"] = "fail"
    with pytest.raises(PgToolError) as caught:
        await inst.backup()
    assert "exit code 3" in str(caught.value)
    assert "connection to server lost" in str(caught.value)
    assert isinstance(inst.store, MemoryStore)
    assert not [k for k in inst.store._objects if k.startswith("backups/")]
    assert await inst.h.repo.list_backups() == []
    assert await inst.h.setting(S_BACKUP_LAST_SUCCESS) is None


async def test_backup_needs_a_confirmed_kit(env: Env, store: MemoryStore, tmp_path: Path) -> None:
    inst = Instance(env, store, tmp_path)
    await inst.keyring.check(inst.h.repo)
    await lifecycle.setup_keys(inst.keyring, inst.h.repo, actor_id=None)
    with pytest.raises(Exception) as caught:
        await inst.backup()
    assert getattr(caught.value, "code", None) == "setup_incomplete"


# --- restore ------------------------------------------------------------------------------


async def test_backup_restore_round_trip(inst: Instance, tmp_path: Path) -> None:
    seed = copy.deepcopy(inst.h.memory)
    row = await inst.backup()
    target = MemoryTarget(seed)
    result = await inst.restore(target, inst.issued.kit)
    assert result.backup_id == row.id
    assert result.instance_id == inst.issued.instance_id
    assert result.plaintext_bytes == len(dump_bytes())
    assert not result.reconciled
    assert result.status.code == "ready"
    assert (tmp_path / "restored.bin").read_bytes() == dump_bytes()
    assert (tmp_path / "restored.bin.committed").exists()
    record = inst.record("restore")
    argv = record["argv"]
    assert isinstance(argv, list)
    for flag in ("--single-transaction", "--exit-on-error", "--no-owner", "--dbname=restored"):
        assert flag in argv
    assert record["pgpassword"] == "pw"
    assert record["openphotos_env"] == []


async def test_restore_picks_the_newest_backup_or_the_one_asked_for(
    inst: Instance, tmp_path: Path
) -> None:
    first = await inst.backup()
    second = await inst.backup()
    listed = await backups.list_bucket_backups(inst.store)
    assert [b.id for b in listed] == [second.id, first.id]
    result = await inst.restore(MemoryTarget(copy.deepcopy(inst.h.memory)), inst.issued.kit)
    assert result.backup_id == second.id
    result = await inst.restore(
        MemoryTarget(copy.deepcopy(inst.h.memory)), inst.issued.kit, backup_id=first.id
    )
    assert result.backup_id == first.id


async def test_tampered_backup_is_not_restored(inst: Instance, tmp_path: Path) -> None:
    row = await inst.backup()
    assert isinstance(inst.store, MemoryStore)
    data, info = inst.store._objects[row.key]
    damaged = bytearray(data)
    damaged[-5] ^= 0x01  # in the final chunk: earlier chunks were already sent to pg_restore
    inst.store._objects[row.key] = (bytes(damaged), info)
    with pytest.raises(backups.BackupError) as caught:
        await inst.restore(MemoryTarget(copy.deepcopy(inst.h.memory)), inst.issued.kit)
    assert caught.value.code == "backup_auth_failed"
    assert not (tmp_path / "restored.bin.committed").exists()


async def test_restore_with_the_wrong_kit(inst: Instance) -> None:
    await inst.backup()
    _, other = MasterKey.generate()
    with pytest.raises(backups.BackupError) as caught:
        await inst.restore(MemoryTarget(None), other)
    assert caught.value.code == "master_key_mismatch"
    assert other not in str(caught.value)


async def test_restore_refuses_a_database_that_is_not_empty(inst: Instance, tmp_path: Path) -> None:
    await inst.backup()
    with pytest.raises(backups.BackupError) as caught:
        await inst.restore(MemoryTarget(None, empty=False), inst.issued.kit)
    assert caught.value.code == "restore_target_not_empty"
    assert not (tmp_path / "restored.bin").exists()


async def test_restore_of_a_backup_older_than_a_rotation_reconciles_keys(
    inst: Instance, tmp_path: Path
) -> None:
    master, instance_id = inst.keyring.require_master()
    config_id = await inst.h.add_credentials(None)
    sealed = seal_secret(
        master, b"{}", instance_id=instance_id, name=storage_credentials_name(config_id)
    )
    await inst.h.repo.set_sealed_credentials(config_id, sealed)
    await inst.h.repo.commit()
    seed = copy.deepcopy(inst.h.memory)  # the database as the dump will contain it
    row = await inst.backup()

    issued = await lifecycle.prepare_master_rotation(inst.keyring, inst.h.repo, actor_id=None)
    await lifecycle.commit_master_rotation(
        inst.keyring,
        inst.h.repo,
        answers_for(issued.kit, issued.challenge.groups),
        actor_id=None,
        store=inst.store,
    )
    # The old kit no longer matches the bucket.
    with pytest.raises(backups.BackupError) as caught:
        await inst.restore(MemoryTarget(copy.deepcopy(seed)), inst.issued.kit)
    assert caught.value.code == "master_key_mismatch"

    target = MemoryTarget(seed)
    result = await inst.restore(target, issued.kit, backup_id=row.id)
    assert result.reconciled
    assert result.status.code == "ready"
    restored = target.repos[-1].committed
    assert restored.settings[S_MASTER_KEY_ID] == issued.master_key_id
    assert {r.master_key_id.hex() for r in restored.keys.values()} == {issued.master_key_id}
    assert {(r.kind, r.version) for r in restored.keys.values()} == {
        (KekKind.SYSTEM, 1),
        (KekKind.LIBRARY, 1),
    }
    # Credentials sealed under the old key cannot be opened: cleared, to be entered again.
    assert restored.credentials[config_id] is None
    assert "backup.restore.keys_reconciled" in [a[0] for a in restored.audit]


# --- retention ----------------------------------------------------------------------------


async def test_choose_kind_and_prune(store: MemoryStore) -> None:
    repo = MemoryKeyRepository()
    now = utcnow()
    assert await backups.choose_kind(repo, now) == "weekly"
    rows: list[BackupRow] = []
    for day in range(30):
        created = now - timedelta(days=30 - day)
        kind = "weekly" if day % 7 == 0 else "daily"
        backup_id = uuid.uuid4()
        row = BackupRow(backup_id, f"backups/{backup_id}", 10, 5, b"\x00" * 108, kind, created)
        await store.put(row.key, b"x")
        await repo.insert_backup(row)
        rows.append(row)
    await repo.commit()
    assert await backups.choose_kind(repo, now) == "daily"  # a weekly one is 2 days old
    await repo.rollback()
    deleted = await backups.prune_backups(repo, store, keep_daily=3, keep_weekly=2)
    remaining = await repo.list_backups()
    await repo.rollback()
    assert len([r for r in remaining if r.kind == "daily"]) == 3
    assert len([r for r in remaining if r.kind == "weekly"]) == 2
    assert remaining[0].id == rows[-1].id  # the newest is always kept
    assert len(deleted) == 30 - 5
    for backup_id in deleted:
        assert not await store.exists(f"backups/{backup_id}")


# --- the daily run ------------------------------------------------------------------------


SETTINGS = Settings(database_url=SOURCE_URL)


async def _health(inst: Instance) -> BackupHealth:
    return await backup_health(inst.h.repo, warn_hours=48)


async def test_a_failed_run_is_recorded_and_a_good_one_clears_it(
    inst: Instance, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def tools(_settings: Settings, _url: str) -> PgTools:
        return TOOLS

    monkeypatch.setattr(PgTools, "for_database", tools)
    assert (await _health(inst)).state == "none"
    monkeypatch.setenv("FAKE_PG_MODE", "fail")
    with pytest.raises(PgToolError):
        await backups.run_backup(inst.keyring, inst.h.repo, inst.store, SETTINGS)
    health = await _health(inst)
    assert (health.state, health.problem) == ("failing", "pg_tool_failed")
    assert "connection to server lost" in str(health.detail)
    assert "s3cret-db-password" not in str(health.detail)

    monkeypatch.delenv("FAKE_PG_MODE")
    await backups.run_backup(inst.keyring, inst.h.repo, inst.store, SETTINGS)
    health = await _health(inst)
    assert (health.state, health.problem) == ("ok", None)
    assert health.last_success_at is not None


async def test_a_run_that_hangs_is_given_up(
    inst: Instance, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def tools(_settings: Settings, _url: str) -> PgTools:
        await asyncio.sleep(60)
        return TOOLS

    monkeypatch.setattr(PgTools, "for_database", tools)
    with pytest.raises(TimeoutError):
        await backups.run_backup(inst.keyring, inst.h.repo, inst.store, SETTINGS, seconds=0.05)
    assert (await _health(inst)).problem == "backup_timed_out"


async def test_when_a_backup_is_due(inst: Instance) -> None:
    repo, store, now = inst.h.repo, inst.store, utcnow()
    assert await backups.backup_due(repo, store)
    row = await inst.backup()
    assert not await backups.backup_due(repo, store)
    assert not await backups.backup_due(repo, store, now + timedelta(hours=22))
    assert await backups.backup_due(repo, store, now + timedelta(hours=24))
    assert await backups.backup_due(repo, store, now + timedelta(days=30))
    # A clock that was wrong when the last one was made does not stop the backups.
    assert await backups.backup_due(repo, store, now - timedelta(days=30))
    await store.delete([row.key])
    assert await backups.backup_due(repo, store)


async def test_a_backup_is_due_sooner_after_many_changes(inst: Instance) -> None:
    repo, store = inst.h.repo, inst.store
    assert isinstance(repo, MemoryKeyRepository)
    repo.changes = [utcnow() - timedelta(minutes=5)] * 100  # before the backup: they are in it
    await inst.backup()
    now = utcnow()

    async def due(hours: float) -> bool:
        return await backups.backup_due(repo, store, now + timedelta(hours=hours))

    assert not await due(7)
    repo.changes += [now + timedelta(hours=1)] * 24
    assert not await due(7)
    repo.changes.append(now + timedelta(hours=6))
    assert not await due(5)  # at most every six hours
    assert not await due(6.4)  # somebody may still be at it
    assert await due(6.6)
    await inst.backup()
    assert not await due(5)


async def test_more_backups_do_not_push_out_the_older_days(store: MemoryStore) -> None:
    now = utcnow().replace(hour=22, minute=0)

    async def left(per_day: int) -> list[timedelta]:
        """The ages of what is left after 90 days with so many backups a day, pruned each time."""
        repo = MemoryKeyRepository()
        for n in range(90 * per_day):
            at = now - timedelta(days=90) + timedelta(days=(n + 1) / per_day)
            row_id = uuid.uuid4()
            kind = await backups.choose_kind(repo, at)
            row = BackupRow(row_id, f"backups/{row_id}", 10, 5, b"\x00" * 108, kind, at)
            await store.put(row.key, b"x")
            await repo.insert_backup(row)
            await repo.commit()
            await backups.prune_backups(repo, store, keep_daily=14, keep_weekly=8)
        return [now - row.created_at for row in await repo.list_backups()]

    once, often = await left(1), await left(4)
    assert {age.days for age in often} >= {age.days for age in once}
    # One for each day, and all of the last week: the one from before a mistake is among them.
    assert len([age for age in often if age < timedelta(days=7)]) == 4 * 7
    assert len(often) <= 4 * 7 + (len(once) - 7) + 1


# --- tools and the command line -----------------------------------------------------------


def test_the_tools_match_the_version_of_the_server(tmp_path: Path) -> None:
    for major in (16, 17, 18):
        folder = tmp_path / str(major) / "bin"
        folder.mkdir(parents=True)
        for tool in ("pg_dump", "pg_restore"):
            (folder / tool).write_text("")
    settings = Settings(
        pg_dump_path=f"{tmp_path}/{{major}}/bin/pg_dump",
        pg_restore_path=f"{tmp_path}/{{major}}/bin/pg_restore",
    )
    tools = PgTools.for_server(settings, Server(17, "public"))
    assert tools.dump_command()[0] == f"{tmp_path}/17/bin/pg_dump"
    assert tools.restore_command("db")[0] == f"{tmp_path}/17/bin/pg_restore"
    for major in (15, 19):
        with pytest.raises(PgUnusable) as caught:
            PgTools.for_server(settings, Server(major, "public"))
        assert caught.value.code == "postgres_version_unsupported"
        assert f"PostgreSQL {major}." in str(caught.value)
        assert "PostgreSQL 16, 17, 18." in str(caught.value)
    missing = Settings(pg_dump_path=f"{tmp_path}/nowhere/{{major}}/pg_dump")
    with pytest.raises(PgUnusable) as caught:
        PgTools.for_server(missing, Server(17, "public"))
    assert caught.value.code == "pg_tools_missing"


def test_vectors_stay_out_of_backups() -> None:
    left_out = [a for a in PgTools().dump_command() if a.startswith("--exclude")]
    assert left_out == [
        "--exclude-table-data=*.asset_vectors",
        "--exclude-table-data=*.face_vectors",
        "--exclude-table-data=*.asset_texts",
        "--exclude-table-data=*.people_merges",
    ]


def test_only_our_schema_is_dumped_and_restored() -> None:
    tools = PgTools(schema='odd "name"*')
    assert tools.dump_command()[-1] == '--schema="odd ""name""*"'
    assert tools.restore_command("db")[-1] == '--schema=odd "name"*'
    assert not [a for a in PgTools().dump_command() if a.startswith("--schema")]


async def test_bucket_backups_are_listed_without_a_database(
    inst: Instance, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    row = await inst.backup()
    monkeypatch.setattr(cli, "create_store", lambda _settings: inst.store)
    settings = Settings(
        database_url="postgresql+psycopg://nobody@nowhere.invalid/none", storage_provider="s3"
    )
    assert await cli.backup_list(settings, bucket=True) == cli.EXIT_OK
    assert str(row.id) in capsys.readouterr().out


def test_the_database_url_is_not_taken_from_the_command_line() -> None:
    parser = cli.build_parser()
    parsed = parser.parse_args(["backup", "restore", "--database-url-file", "target"])
    assert parsed.database_url_file == Path("target")
    with pytest.raises(SystemExit):
        parser.parse_args(["backup", "restore", "--database-url", SOURCE_URL])


def test_connection_for_keeps_the_password_out_of_arguments() -> None:
    conn = connection_for(
        "postgresql+psycopg://u:p%40ss@h:6543/db?sslmode=require&application_name=x"
    )
    assert conn.dbname == "db"
    assert conn.env["PGPASSWORD"] == "p@ss"
    assert conn.env["PGSSLMODE"] == "require"
    assert conn.env["PGHOST"] == "h" and conn.env["PGPORT"] == "6543"
    assert "p@ss" not in repr(conn)
    with pytest.raises(ValueError):
        connection_for("sqlite:///x.db")


@pytest.mark.anyio
async def test_a_child_whose_output_nobody_reads_can_be_stopped() -> None:
    """A backup that is cut off while the bucket is slower than ``pg_dump``: its pipe is full."""
    proc = await asyncio.create_subprocess_exec(
        sys.executable,
        "-c",
        "import sys; sys.stdout.buffer.write(bytes(8_000_000))",
        stdout=asyncio.subprocess.PIPE,
    )
    assert proc.stdout is not None
    await proc.stdout.read(1)
    await asyncio.sleep(0.5)  # the buffer fills
    await asyncio.wait_for(stop(proc), 20)
    assert proc.returncode is not None
