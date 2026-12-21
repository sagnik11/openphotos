"""/api/admin: owner-only instance administration.

Users, roles, invites and reset links are managed in the auth service (``auth/``). Storage,
keys and feature switches will join this router in later issues.
"""

from typing import Annotated

from fastapi import APIRouter, Query, Response
from sqlalchemy import select

from openphotos.api.errors import error_responses
from openphotos.api.schemas import AuditEntry
from openphotos.auth.deps import Db, Owner
from openphotos.db.models import AuditLog

router = APIRouter(prefix="/admin", tags=["admin"], responses=error_responses(401, 403))


@router.get("/audit-log")
async def audit_log(
    _: Owner,
    db: Db,
    response: Response,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
) -> list[AuditEntry]:
    """The most recent audit log entries (sign-ins, user changes, ...), newest first."""
    response.headers["Cache-Control"] = "no-store"
    rows = await db.scalars(
        select(AuditLog).order_by(AuditLog.at.desc(), AuditLog.id.desc()).limit(limit)
    )
    return [
        AuditEntry(
            id=row.id,
            at=row.at,
            actor_id=row.actor_id,
            action=row.action,
            target=row.target,
            detail=row.detail,
        )
        for row in rows
    ]
