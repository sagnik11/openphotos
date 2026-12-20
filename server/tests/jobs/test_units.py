"""Pure unit tests: no database needed."""

import asyncio
import signal
import sys
from datetime import timedelta
from typing import Any

import pytest

from openphotos import worker
from openphotos.config import Settings
from openphotos.jobs import queue
from openphotos.jobs.registry import StageSpec, load_handlers, register
from openphotos.jobs.runner import listen_dsn
from openphotos.keys.keyring import Keyring, KeyStatus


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
async def test_wait_for_keys_waits_in_setup_mode_then_proceeds(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    setup = KeyStatus("setup_required", "set up")
    monkeypatch.setattr(worker, "_check", _fake_check(setup, setup, KeyStatus("ready", "ok")))
    status = await worker.wait_for_keys(NO_ENGINE, Keyring(), asyncio.Event(), interval=0.01)
    assert status is not None and status.code == "ready"


@pytest.mark.anyio
async def test_wait_for_keys_returns_a_refusal(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(worker, "_check", _fake_check(KeyStatus("master_key_missing", "no key")))
    status = await worker.wait_for_keys(NO_ENGINE, Keyring(), asyncio.Event(), interval=0.01)
    assert status is not None and status.refused


@pytest.mark.anyio
async def test_wait_for_keys_stops_when_asked(monkeypatch: pytest.MonkeyPatch) -> None:
    async def always_setup(engine: object, keyring: Keyring) -> KeyStatus:
        return KeyStatus("setup_required", "set up")

    monkeypatch.setattr(worker, "_check", always_setup)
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
