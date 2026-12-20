"""Request and response bodies for /api/auth and /api/users. Fields are camelCase on the wire."""

import uuid
from datetime import datetime
from typing import Annotated, Literal, cast, get_args

from pydantic import BaseModel, ConfigDict, StringConstraints
from pydantic.alias_generators import to_camel

Role = Literal["owner", "admin", "member"]
Purpose = Literal["invite", "reset"]


def as_role(value: str) -> Role:
    """Narrow a database value (kept valid by a CHECK constraint) to ``Role``."""
    if value not in get_args(Role):
        raise ValueError(f"unknown role {value!r}")
    return cast(Role, value)


def as_purpose(value: str) -> Purpose:
    if value not in get_args(Purpose):
        raise ValueError(f"unknown link purpose {value!r}")
    return cast(Purpose, value)


Email = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True,
        to_lower=True,
        min_length=3,
        max_length=254,
        pattern=r"^[^@\s]+@[^@\s]+$",
    ),
]
DisplayName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
# The policy (12 to 1024 characters) is checked in code so it can answer with a specific code;
# this bound only keeps absurd inputs out.
Password = Annotated[str, StringConstraints(min_length=1, max_length=4096)]
Token = Annotated[str, StringConstraints(min_length=1, max_length=256)]


class ApiModel(BaseModel):
    model_config = ConfigDict(
        alias_generator=to_camel, validate_by_name=True, validate_by_alias=True
    )


class RequestModel(ApiModel):
    model_config = ConfigDict(extra="forbid")


# --- Setup and sign-in ------------------------------------------------------------------------


class SetupStatus(ApiModel):
    needs_setup: bool
    setup_token_required: bool


class SetupRequest(RequestModel):
    setup_token: Token | None = None
    email: Email
    display_name: DisplayName
    password: Password


class LoginRequest(RequestModel):
    email: Email
    password: Password


class Me(ApiModel):
    id: uuid.UUID
    email: str
    display_name: str
    role: Role
    library_id: uuid.UUID | None
    created_at: datetime


class SessionInfo(ApiModel):
    id: uuid.UUID
    device: str | None
    created_at: datetime
    last_used_at: datetime
    expires_at: datetime
    current: bool


class PasswordChangeRequest(RequestModel):
    current_password: Password
    new_password: Password


# --- Invite and reset links -------------------------------------------------------------------


class LinkTokenRequest(RequestModel):
    token: Token


class LinkInfo(ApiModel):
    """What a link holder may see before using it. ``email`` and ``displayName`` are only set
    for reset links (the account the link is for)."""

    purpose: Purpose
    role: Role
    expires_at: datetime
    email: str | None = None
    display_name: str | None = None


class InviteAcceptRequest(RequestModel):
    token: Token
    email: Email
    display_name: DisplayName
    password: Password
    # The join screen must show that the server operator can technically read the member's
    # photos (02 SRV-5); the client sends true once the person has seen it.
    acknowledge_operator_access: bool


class PasswordResetRequest(RequestModel):
    token: Token
    new_password: Password


# --- User management --------------------------------------------------------------------------


class UserInfo(ApiModel):
    id: uuid.UUID
    email: str
    display_name: str
    role: Role
    created_at: datetime
    disabled_at: datetime | None


class InviteCreateRequest(RequestModel):
    role: Role = "member"


class LinkCreated(ApiModel):
    """A new invite or reset link. ``token`` is shown once and never stored."""

    id: uuid.UUID
    purpose: Purpose
    role: Role
    token: str
    link: str
    expires_at: datetime


class PendingLink(ApiModel):
    id: uuid.UUID
    purpose: Purpose
    role: Role
    user_id: uuid.UUID | None
    created_by: uuid.UUID
    created_at: datetime
    expires_at: datetime


class RoleChangeRequest(RequestModel):
    role: Role
