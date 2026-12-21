"""Request and response bodies. Fields are camelCase on the wire.

Sign-in, invites and user management live in the auth service (``auth/``); its routes and
bodies are documented in ``auth/README.md``.
"""

import uuid
from datetime import datetime
from typing import Any, Literal, cast, get_args

from pydantic import BaseModel, ConfigDict
from pydantic.alias_generators import to_camel

Role = Literal["owner", "admin", "member"]


def as_role(value: str) -> Role:
    """Narrow a database value (kept valid by a CHECK constraint) to ``Role``."""
    if value not in get_args(Role):
        raise ValueError(f"unknown role {value!r}")
    return cast(Role, value)


class ApiModel(BaseModel):
    model_config = ConfigDict(
        alias_generator=to_camel, validate_by_name=True, validate_by_alias=True
    )


class RequestModel(ApiModel):
    """A request body: unknown fields are refused."""

    model_config = ConfigDict(extra="forbid")


class Me(ApiModel):
    id: uuid.UUID
    email: str
    display_name: str
    role: Role
    library_id: uuid.UUID
    created_at: datetime


class AuditEntry(ApiModel):
    id: uuid.UUID
    at: datetime
    actor_id: uuid.UUID | None
    action: str
    target: str | None
    detail: dict[str, Any] | None
