"""How the database backups are doing, for the key status and Admin > Storage.

Made from two settings that ``openphotos.backups.service`` writes: when the last backup finished,
and why the last try did not.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Literal

from openphotos.keys.repo import (
    S_BACKUP_FAILURE,
    S_BACKUP_LAST_SUCCESS,
    KeyRepository,
    parse_time,
    utcnow,
)

BACKUP_SETTINGS = (S_BACKUP_LAST_SUCCESS, S_BACKUP_FAILURE)

BackupState = Literal["ok", "failing", "overdue", "none"]


@dataclass(frozen=True, slots=True)
class BackupHealth:
    state: BackupState
    last_success_at: datetime | None
    #: The failure since then: its code, what the tool said, and when.
    problem: str | None = None
    detail: str | None = None
    failed_at: datetime | None = None
    #: Photos and videos added since the last backup. ``None``: there is none yet.
    photos_since: int | None = None


async def backup_health(repo: KeyRepository, *, warn_hours: int) -> BackupHealth:
    return health_from(await repo.get_settings(BACKUP_SETTINGS), warn_hours=warn_hours)


def health_from(settings: Mapping[str, Any], *, warn_hours: int) -> BackupHealth:
    """The same from ``BACKUP_SETTINGS`` that were read already."""
    last = parse_time(settings.get(S_BACKUP_LAST_SUCCESS))
    raw = settings.get(S_BACKUP_FAILURE)
    if isinstance(raw, dict):
        failure: dict[str, Any] = raw
        return BackupHealth(
            "failing",
            last,
            str(failure.get("code")),
            failure.get("detail"),
            parse_time(failure.get("at")),
        )
    if last is None:
        return BackupHealth("none", None)
    late = utcnow() - last > timedelta(hours=warn_hours)
    return BackupHealth("overdue" if late else "ok", last)
