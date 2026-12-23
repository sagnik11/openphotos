"""Pure unit tests: no database needed."""

import asyncio
import logging
import signal
import sys
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from openphotos import worker
from openphotos.config import Settings
from openphotos.crypto.master import MasterKey
from openphotos.jobs import queue
from openphotos.jobs.registry import JobContext, StageSpec, load_handlers, register
from openphotos.jobs.runner import listen_dsn, waiting_reason
from openphotos.jobs.scratch import ScratchBusy, ScratchFull
from openphotos.jobs.trash import orphan_sweep
from openphotos.keys.errors import KeyLifecycleError
from openphotos.keys.keyring import KEYSTORE_UNAVAILABLE, Keyring, KeyStatus
from openphotos.storage.factory import StorageConfigError, StorageNotConfigured, create_store
from openphotos.storage.runtime import StoreProvider


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


def test_backoff_doubles_and_caps() -> None:
    assert [queue.backoff_delay(n).total_seconds() for n in (1, 2, 3, 4)] == [30, 60, 120, 240]
    assert queue.backoff_delay(0) == timedelta(seconds=30)
    assert queue.backoff_delay(50) == queue.BACKOFF_CAP
    assert queue.backoff_delay(3, base=timedelta(seconds=1)) == timedelta(seconds=4)


def test_stage_names_are_validated() -> None:
    for bad in ("", "Thumb", "1st", "a b", "a_b", "x;drop"):
        with pytest.raises(ValueError):
            queue._check_stage(bad)
    for good in ("thumb", "face-detect", "p2"):
        queue._check_stage(good)


def test_register_builds_a_spec_and_refuses_duplicates() -> None:
    registry: dict[str, StageSpec] = {}

    @register("demo", version="3", concurrency=2, timeout=5, registry=registry)
    async def demo(ctx: Any) -> None:  # pragma: no cover - never run
        return None

    spec = registry["demo"]
    assert (spec.version, spec.concurrency, spec.timeout) == ("3", 2, 5)
    assert spec.max_attempts == queue.DEFAULT_MAX_ATTEMPTS
    with pytest.raises(ValueError):
        register("demo", version="4", registry=registry)(demo)
    with pytest.raises(ValueError):
        register("Bad Name", version="1", registry=registry)
    with pytest.raises(ValueError):
        register("zero", version="1", concurrency=0, registry=registry)


def test_builtin_stages_are_registered() -> None:
    assert {"noop", "selftest"} <= set(load_handlers())


def test_listen_dsn_drops_the_driver_and_keeps_the_password() -> None:
    dsn = listen_dsn("postgresql+psycopg://u:p%40ss@db:5432/photos")
    assert dsn == "postgresql://u:p%40ss@db:5432/photos"


@pytest.mark.anyio
async def test_signal_handlers_request_a_stop_then_hurry() -> None:
    stop, hurry = asyncio.Event(), asyncio.Event()
    sigs = [s for s in (getattr(signal, n, None) for n in ("SIGINT", "SIGTERM")) if s]
    previous = {s: signal.getsignal(s) for s in sigs}
    loop = asyncio.get_running_loop()
    try:
        worker.install_signal_handlers(loop, stop, hurry)
        signal.raise_signal(signal.SIGINT)
        await asyncio.sleep(0.1)
        assert stop.is_set() and not hurry.is_set()
        signal.raise_signal(signal.SIGINT)
        await asyncio.sleep(0.1)
        assert hurry.is_set()
    finally:
        for s in sigs:
            if sys.platform != "win32":
                loop.remove_signal_handler(s)
            signal.signal(s, previous[s] or signal.SIG_DFL)


NO_ENGINE: Any = None  # the fake checks never touch it


def _fake_check(*statuses: KeyStatus) -> Any:
    answers = iter(statuses)

    async def fake(engine: object, keyring: Keyring) -> KeyStatus:
        return next(answers)

    return fake


@pytest.mark.anyio
async def test_wait_for_keys_waits_for_the_database_then_returns_the_verdict(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    down = KeyStatus(KEYSTORE_UNAVAILABLE, "no database")
    setup = KeyStatus("setup_required", "set up")
    monkeypatch.setattr(worker, "_check", _fake_check(down, down, setup))
    # Setup mode is a verdict: the Worker starts and waits for ``ready`` itself (it listens for
    # the API's key notifications, which this loop could not).
    status = await worker.wait_for_keys(NO_ENGINE, Keyring(), asyncio.Event(), interval=0.01)
    assert status is not None and status.code == "setup_required"


@pytest.mark.anyio
async def test_wait_for_keys_returns_a_refusal(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(worker, "_check", _fake_check(KeyStatus("master_key_missing", "no key")))
    status = await worker.wait_for_keys(NO_ENGINE, Keyring(), asyncio.Event(), interval=0.01)
    assert status is not None and status.refused


@pytest.mark.anyio
async def test_wait_for_keys_stops_when_asked(monkeypatch: pytest.MonkeyPatch) -> None:
    async def database_down(engine: object, keyring: Keyring) -> KeyStatus:
        return KeyStatus(KEYSTORE_UNAVAILABLE, "no database")

    monkeypatch.setattr(worker, "_check", database_down)
    stop = asyncio.Event()
    task = asyncio.create_task(worker.wait_for_keys(NO_ENGINE, Keyring(), stop, interval=0.01))
    await asyncio.sleep(0.05)
    stop.set()
    assert await asyncio.wait_for(task, 2) is None


@pytest.mark.anyio
async def test_worker_exits_with_code_3_in_key_error_mode(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(worker, "_check", _fake_check(KeyStatus("master_key_mismatch", "wrong")))
    code = await worker.run_worker(Settings(), asyncio.Event(), asyncio.Event())
    assert code == worker.EXIT_KEY_ERROR == 3


# --- setup failures (keys not ready, no bucket yet) ------------------------------------------


def _ready_keyring() -> Keyring:
    keyring = Keyring({})
    keyring.adopt(MasterKey.generate()[0], uuid.uuid4(), confirmed=True)
    return keyring


def test_setup_reason_tells_setup_failures_from_job_failures() -> None:
    ready = _ready_keyring()
    keys = queue.REASON_KEYS_NOT_READY
    for code in (
        "setup_incomplete",
        "keys_not_checked",
        "master_key_changed",
        "master_key_missing",
    ):
        assert waiting_reason(KeyLifecycleError(code, "x"), ready) == keys, code
    for code in ("library_not_found", "key_missing", "key_retired", "keystore_auth_failed"):
        assert waiting_reason(KeyLifecycleError(code, "x"), ready) is None, code
    # keystore_auth_failed is the state only while the keyring says so too.
    refused = Keyring({})
    refused._status = KeyStatus("keystore_auth_failed", "tampered")
    assert waiting_reason(KeyLifecycleError("keystore_auth_failed", "x"), refused) == keys

    assert waiting_reason(StorageNotConfigured("no bucket"), ready) == "storage_not_configured"
    assert waiting_reason(StorageConfigError("bad S3 settings"), ready) is None
    assert waiting_reason(RuntimeError("disk on fire"), ready) is None
    assert waiting_reason(ScratchBusy("claimed"), ready) == "scratch_busy"
    assert waiting_reason(ScratchFull("never fits"), ready) is None
    try:
        try:
            raise KeyLifecycleError("setup_incomplete", "x")
        except KeyLifecycleError as exc:
            raise RuntimeError("wrapped") from exc
    except RuntimeError as wrapped:
        assert waiting_reason(wrapped, ready) == keys


def test_dead_reason_recognises_the_errors_setup_failures_recorded() -> None:
    def recorded(exc: Exception) -> str:  # how the worker writes jobs.error
        return f"{type(exc).__name__}: {exc}"

    unconfirmed = Keyring({})
    unconfirmed.adopt(MasterKey.generate()[0], uuid.uuid4(), confirmed=False)
    setup_mode = Keyring({})
    setup_mode._status = setup_mode._first_run_status()
    assert setup_mode.status.code == "setup_required"
    for keyring in (unconfirmed, setup_mode, Keyring({})):
        with pytest.raises(KeyLifecycleError) as caught:
            keyring.require_master()
        assert queue.dead_reason(recorded(caught.value)) == "keys_not_ready", caught.value
    changed = KeyLifecycleError("master_key_changed", "The master key changed in another process")
    assert queue.dead_reason(recorded(changed)) == "keys_not_ready"

    with pytest.raises(StorageConfigError) as caught_storage:
        create_store(Settings(environment="production", storage_provider="file"))
    assert queue.dead_reason(recorded(caught_storage.value)) == "storage_not_configured"
    assert queue.dead_reason(recorded(StorageNotConfigured("x"))) == "storage_not_configured"

    for other in (None, "", "RuntimeError: disk on fire", "KeyLifecycleError: No library key"):
        assert queue.dead_reason(other) is None


class _NoRows:
    """A session whose storage_config table is empty."""

    async def __aenter__(self) -> "_NoRows":
        return self

    async def __aexit__(self, *exc: object) -> None:
        return None

    def in_transaction(self) -> bool:
        return False

    async def connection(self) -> None:
        return None

    async def scalar(self, statement: object) -> None:
        return None

    async def rollback(self) -> None:
        return None


def _no_keys() -> Any:
    raise AssertionError("no credentials to unseal")


@pytest.mark.anyio
async def test_store_provider_says_no_bucket_is_connected_before_the_wizard() -> None:
    production = Settings(environment="production", storage_provider="file")
    provider = StoreProvider(production, lambda: _NoRows(), _no_keys)  # type: ignore[arg-type]
    with pytest.raises(StorageNotConfigured) as caught:
        await provider.get()
    assert isinstance(caught.value, StorageConfigError)  # existing handlers still catch it
    assert "setup wizard" in str(caught.value)


@pytest.mark.anyio
async def test_orphan_sweep_skips_without_a_bucket() -> None:
    async def no_bucket() -> Any:
        raise StorageNotConfigured("no bucket is connected yet")

    def no_store() -> Any:
        raise AssertionError("the sweep uses the runtime bucket")

    job = queue.ClaimedJob(
        id=uuid.uuid4(),
        library_id=uuid.uuid4(),
        asset_id=None,
        stage="orphan-sweep",
        payload={},
        priority=queue.PRIORITY_BACKFILL,
        attempts=1,
        max_attempts=4,
        version="1",
        worker_id="w",
        lease_expires_at=datetime.now(UTC),
    )
    ctx = JobContext(
        job=job,
        session=None,  # type: ignore[arg-type]
        settings=Settings(),
        keyring=Keyring({}),
        log=logging.LoggerAdapter(logging.getLogger("test")),
        _store=no_store,
        _storage=no_bucket,
    )
    await orphan_sweep(ctx)  # returns: nothing to sweep, nothing failed
