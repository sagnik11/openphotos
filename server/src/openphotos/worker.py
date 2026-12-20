"""Worker entry point. STUB: the job runner (SKIP LOCKED claim loop) is a later issue.

It already runs the key checks of encryption design 5.3 at start and exits non-zero, with the
explanation, when they refuse (missing, damaged or wrong master key, stored keys that fail
authentication), so it can never process jobs under a wrong key.
"""

import asyncio
import logging
import sys

from openphotos.config import get_settings
from openphotos.db.session import create_engine, create_sessionmaker
from openphotos.keys.keyring import Keyring, KeyStatus
from openphotos.keys.sql import SqlKeyRepository
from openphotos.logging import configure_logging

log = logging.getLogger(__name__)

EXIT_KEY_ERROR = 3


async def check_keys(database_url: str) -> KeyStatus:
    engine = create_engine(database_url)
    try:
        async with create_sessionmaker(engine)() as db:
            return await Keyring().check(SqlKeyRepository(db))
    finally:
        await engine.dispose()


def run() -> None:
    settings = get_settings()
    configure_logging(settings.log_level, settings.log_format)
    status = asyncio.run(check_keys(settings.database_url))
    if status.refused or not status.verified:
        log.error("refusing to start (%s): %s", status.code, status.message)
        sys.exit(EXIT_KEY_ERROR)
    log.warning("worker is not implemented yet (OP-010 ships only the skeleton)")
