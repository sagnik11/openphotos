"""Result types for the bucket connection checks (03-architecture.md section 4.5).

Everything here is JSON-safe and free of secrets: messages come from the storage adapters (which
never include credentials) or from this package, and ``details`` holds only plain values such as
counts, region names and rule ids.
"""

from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from typing import Any, Literal, cast, get_args

Status = Literal["ok", "info", "warn", "fail", "unknown", "skipped"]

_STATUSES: tuple[str, ...] = get_args(Status)


@dataclass(frozen=True, slots=True)
class Outcome:
    """What one check found, before it gets an id and a title."""

    status: Status
    message: str
    remediation: str | None = None
    details: dict[str, Any] = field(default_factory=dict[str, Any])


@dataclass(frozen=True, slots=True)
class CheckResult:
    """One named step of the connection check."""

    id: str
    title: str
    status: Status
    message: str
    remediation: str | None = None
    details: dict[str, Any] = field(default_factory=dict[str, Any])
    duration_ms: int = 0

    @classmethod
    def of(cls, step_id: str, title: str, outcome: Outcome, duration_ms: int = 0) -> "CheckResult":
        return cls(
            id=step_id,
            title=title,
            status=outcome.status,
            message=outcome.message,
            remediation=outcome.remediation,
            details=outcome.details,
            duration_ms=duration_ms,
        )


@dataclass(frozen=True, slots=True)
class CheckReport:
    provider: str
    bucket: str
    checked_at: datetime
    results: list[CheckResult]

    @property
    def can_save(self) -> bool:
        """A failed step blocks saving. Warnings and unknowns never do."""
        return not any(r.status == "fail" for r in self.results)

    @property
    def counts(self) -> dict[str, int]:
        counts = dict.fromkeys(_STATUSES, 0)
        for r in self.results:
            counts[r.status] += 1
        return counts

    @property
    def overall(self) -> Literal["ok", "warn", "unknown", "fail"]:
        """The worst of ``fail``, ``warn`` and ``unknown``; ``ok`` otherwise (``info`` and
        ``skipped`` never worsen it)."""
        for level in ("fail", "warn", "unknown"):
            if any(r.status == level for r in self.results):
                return cast(Literal["ok", "warn", "unknown", "fail"], level)
        return "ok"

    def step(self, step_id: str) -> CheckResult | None:
        return next((r for r in self.results if r.id == step_id), None)

    def to_json(self) -> dict[str, Any]:
        """The form stored in ``storage_config.last_check_report``."""
        return {
            "provider": self.provider,
            "bucket": self.bucket,
            "checked_at": self.checked_at.isoformat(),
            "results": [asdict(r) for r in self.results],
        }

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> "CheckReport":
        return cls(
            provider=data["provider"],
            bucket=data["bucket"],
            checked_at=datetime.fromisoformat(data["checked_at"]).astimezone(UTC),
            results=[CheckResult(**r) for r in data["results"]],
        )
