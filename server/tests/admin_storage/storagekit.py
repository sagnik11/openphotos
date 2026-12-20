"""Helpers shared by the /api/admin/storage tests."""

import uuid
from dataclasses import dataclass, field

from openphotos.storage import MemoryStore
from openphotos.storage.checks import CheckResult, Outcome
from openphotos.storage.connection import Connection, Credentials, StorageSettings


class FakeInspector:
    """Bucket-level findings the test wants the checks to see."""

    def __init__(self) -> None:
        self.results: list[CheckResult] = []
        self.anonymous: bool | None = False

    def set(self, step: str, status: str, message: str = "finding") -> None:
        self.results = [r for r in self.results if r.id != step]
        outcome = Outcome(status, message)  # type: ignore[arg-type]
        self.results.append(CheckResult.of(step, step, outcome))

    async def bucket_checks(self) -> list[CheckResult]:
        return list(self.results)

    async def anonymous_read(self, key: str) -> bool | None:
        return self.anonymous


@dataclass
class Backend:
    """What ``connect`` hands out, and what it was asked for."""

    store: MemoryStore = field(default_factory=MemoryStore)
    inspector: FakeInspector = field(default_factory=FakeInspector)
    calls: list[tuple[StorageSettings, Credentials | None]] = field(default_factory=list)

    def __call__(self, settings: StorageSettings, credentials: Credentials | None) -> Connection:
        self.calls.append((settings, credentials))
        return Connection(self.store, self.inspector)


@dataclass
class Actor:
    """The signed-in user for the next requests; change ``role`` or ``user_id`` mid-test."""

    user_id: uuid.UUID
    role: str = "owner"
    session_age_hours: float = 0.0
