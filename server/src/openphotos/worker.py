"""Worker entry point (``worker`` script and ``openphotos worker``): the job runner (OP-022).

Start-up runs the key checks of encryption design 5.3 and refuses to process jobs under a wrong
key: a refusal (missing, damaged or wrong master key, stored keys that fail authentication)
exits with code 3 and the explanation. While the database is not reachable it waits and
re-checks instead of exiting, so the stack can be started in any order. Then it runs
``jobs.runner.Worker`` until SIGTERM or SIGINT. The worker claims jobs only while the key status
is ``ready`` (the recovery kit confirmed): in setup mode it runs but waits, and it follows key
changes the API makes (``NOTIFY openphotos_keys``) without a restart.
"""

import asyncio
import contextlib
import logging
import signal
import sys

from sqlalchemy.ext.asyncio import AsyncEngine

from openphotos.config import Settings, get_settings
from openphotos.db.session import create_engine, create_sessionmaker
from openphotos.jobs.registry import load_handlers
from openphotos.jobs.runner import Worker, listen_dsn
from openphotos.keys.keyring import Keyring, KeyStatus
from openphotos.keys.sql import SqlKeyRepository
from openphotos.logging import configure_logging
from openphotos.storage.runtime import StoreProvider

log = logging.getLogger(__name__)

EXIT_KEY_ERROR = 3
KEY_WAIT_SECONDS = 5.0


async def check_keys(database_url: str, keyring: Keyring | None = None) -> KeyStatus:
    engine = create_engine(database_url)
    try:
        return await _check(engine, keyring or Keyring())
    finally:
        await engine.dispose()


async def _check(engine: AsyncEngine, keyring: Keyring) -> KeyStatus:
    async with create_sessionmaker(engine)() as db:
        return await keyring.check(SqlKeyRepository(db))


def install_signal_handlers(
    loop: asyncio.AbstractEventLoop, stop: asyncio.Event, hurry: asyncio.Event
) -> None:
    """First SIGINT/SIGTERM starts a graceful stop, a second skips the grace period.

    ``loop.add_signal_handler`` does not exist on Windows' event loops, so fall back to
    ``signal.signal`` and hop back onto the loop thread. SIGBREAK is Ctrl+Break on Windows.
    """

    def request() -> None:
        if stop.is_set():
            hurry.set()
        else:
            log.info("shutdown requested; finishing running jobs")
            stop.set()

    for name in ("SIGINT", "SIGTERM", "SIGBREAK"):
        sig = getattr(signal, name, None)
        if sig is None:
            continue
        try:
            loop.add_signal_handler(sig, request)
        except (NotImplementedError, RuntimeError, ValueError):
            signal.signal(sig, lambda *_args: loop.call_soon_threadsafe(request))


async def wait_for_keys(
    engine: AsyncEngine,
    keyring: Keyring,
    stop: asyncio.Event,
    *,
    interval: float = KEY_WAIT_SECONDS,
) -> KeyStatus | None:
    """Block until the key checks reach a verdict (the database answers). Returns the status,
    or None when stopped.

    Only a refusal is decided here (the caller exits). Setup mode is not waited out here: the
    ``Worker`` waits for ``ready`` itself, listening for the API's key notifications, so the kit
    confirmation reaches it at once and a later change of the keys does too.
    """
    waiting = False
    while not stop.is_set():
        keyring.invalidate()
        try:
            status = await _check(engine, keyring)
        except Exception as exc:
            status = None
            log.warning("key check could not reach the database (%s)", type(exc).__name__)
        if status is not None and status.verified:
            return status
        if not waiting:
            log.warning("waiting for the database to check the keys")
            waiting = True
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(stop.wait(), timeout=interval)
    return None


async def run_worker(settings: Settings, stop: asyncio.Event, hurry: asyncio.Event) -> int:
    engine = create_engine(settings.database_url)
    try:
        keyring = Keyring(cache_ttl=settings.key_cache_ttl_seconds)
        status = await wait_for_keys(engine, keyring, stop)
        if status is not None and status.refused:
            log.error("refusing to start (%s): %s", status.code, status.message)
            return EXIT_KEY_ERROR
        if status is None:
            return 0
        sessionmaker = create_sessionmaker(engine)
        # The same bucket as the API: the saved connection, else the environment settings.
        storage = StoreProvider(
            settings, sessionmaker, lambda: keyring.require_master(allow_unconfirmed=True)
        )
        worker = Worker(
            sessionmaker,
            settings,
            keyring,
            storage=storage,
            registry=load_handlers(),
            listen_url=listen_dsn(settings.database_url),
            poll_interval=settings.worker_poll_seconds,
            reclaim_interval=settings.worker_reclaim_seconds,
            grace=settings.worker_grace_seconds,
            max_concurrency=settings.worker_max_concurrency,
            key_checks=True,  # claim only while the keys are ``ready``; follow key changes
        )
        try:
            await worker.run(stop, hurry)
        finally:
            await storage.aclose()
        return 0
    finally:
        await engine.dispose()


async def _main(settings: Settings) -> int:
    stop, hurry = asyncio.Event(), asyncio.Event()
    install_signal_handlers(asyncio.get_running_loop(), stop, hurry)
    return await run_worker(settings, stop, hurry)


def main() -> int:
    settings = get_settings()
    configure_logging(settings.log_level, settings.log_format)
    if sys.platform == "win32":
        # psycopg's async mode cannot use the default Proactor loop.
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    return asyncio.run(_main(settings))


def run() -> None:
    sys.exit(main())
