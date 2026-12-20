"""Audit log entries for security-relevant events (03-architecture.md section 7).

Details carry ids, roles, reasons and the client address, never passwords, tokens, hashes or
an attempted sign-in identifier (people sometimes type a password into the email field).
"""

import uuid
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from openphotos.db.models import AuditLog

_FORBIDDEN_KEYS = frozenset({"password", "token", "hash", "secret", "email", "cookie"})


def _check_detail(detail: dict[str, Any]) -> None:
    for key in detail:
        lowered = key.lower()
        if any(word in lowered for word in _FORBIDDEN_KEYS):
            raise ValueError(f"audit detail must not contain {key!r}")


def audit(
    db: AsyncSession,
    action: str,
    *,
    actor_id: uuid.UUID | None = None,
    target: uuid.UUID | str | None = None,
    **detail: Any,
) -> None:
    """Add an audit row to the session; it is written with the caller's commit."""
    _check_detail(detail)
    db.add(
        AuditLog(
            action=action,
            actor_id=actor_id,
            target=str(target) if target is not None else None,
            detail=detail or None,
        )
    )
