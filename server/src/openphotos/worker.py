"""Worker entry point. STUB: the job runner (SKIP LOCKED claim loop) is a later issue."""

import logging

from openphotos.config import get_settings
from openphotos.logging import configure_logging

log = logging.getLogger(__name__)


def run() -> None:
    settings = get_settings()
    configure_logging(settings.log_level, settings.log_format)
    log.warning("worker is not implemented yet (OP-010 ships only the skeleton)")
