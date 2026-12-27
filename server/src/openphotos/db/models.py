"""Schema v1 (03-architecture.md section 8), the tables needed through Phase 2.

Conventions:
- Primary keys are UUIDv7, generated in Python (``openphotos.ids.uuid7``) or by the auth service
  (``auth/src/ids.ts``).
- Columns are the snake_case form of the documented camelCase fields.
- Every library-scoped table has ``library_id``. Instance-level tables (users and the other
  Better Auth tables, invites, storage_config, settings, audit_log, system_keys, db_backups,
  download_links, agent_links, places) do not.
- Closed value sets (roles, states, stages) are ``text`` plus a CHECK constraint, not native
  Postgres enums, so adding a value is a one-line migration.
- The account tables (users, sessions, accounts, verifications, rate_limits, passkeys, jwks and
  oauth_*) are written by the auth service (Better Auth, ``auth/``). Alembic still owns their
  schema; the field mapping is ``auth/src/schema.ts``, and the two must change together.

Deliberately not here yet (later issues add them in their own migrations): events, share links and
graph edges. Vectors are sealed ``bytea`` columns: the ``vector`` extension is not used.
"""

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    REAL,
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    Double,
    FetchedValue,
    ForeignKey,
    Identity,
    Index,
    Integer,
    LargeBinary,
    MetaData,
    Numeric,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, UUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from openphotos.ids import uuid7

# Some models have a column named ``bytes``, which shadows the builtin inside the class body.
Blob = bytes

NAMING_CONVENTION = {
    "ix": "ix_%(table_name)s_%(column_0_N_name)s",
    "uq": "uq_%(table_name)s_%(column_0_N_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING_CONVENTION)


def _pk() -> Mapped[uuid.UUID]:
    return mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid7)


def _created_at() -> Mapped[datetime]:
    return mapped_column(DateTime(timezone=True), server_default=func.now())


def _library_fk() -> Mapped[uuid.UUID]:
    return mapped_column(
        UUID(as_uuid=True), ForeignKey("libraries.id", ondelete="CASCADE"), index=True
    )


def _in(column: str, values: tuple[str, ...], name: str) -> CheckConstraint:
    quoted = ", ".join(f"'{v}'" for v in values)
    return CheckConstraint(f"{column} IN ({quoted})", name=name)


def _key_checks() -> tuple[CheckConstraint, ...]:
    """Constraints shared by ``library_keys`` and ``system_keys`` (encryption design 2.2, 8)."""
    return (
        _in("state", KEY_STATES, "state"),
        CheckConstraint("version >= 1", name="version_positive"),
        CheckConstraint("length(master_key_id) = 8", name="master_key_id_len"),
        CheckConstraint("wrapped_key IS NULL OR length(wrapped_key) = 69", name="wrapped_key_len"),
        CheckConstraint("state = 'retired' OR wrapped_key IS NOT NULL", name="wrapped_key_present"),
    )


ROLES = ("owner", "admin", "member")
# ``all``: invited to the server; ``albums``: by sharing an album (``sharing.library``).
LIBRARY_ACCESS = ("all", "albums")
INVITE_PURPOSES = ("invite", "reset")
ASSET_KINDS = ("photo", "video")
# Mirrors ``openphotos.media.dates.DateSource`` (0007 widened the set from OP-025's chain).
TAKEN_AT_SOURCES = (
    "exif",
    "exif-no-tz",
    "exif-other",
    "xmp",
    "iptc",
    "video-meta",
    "gps",
    "filename",
    "file-mtime",
    "upload-time",
    "user",
)
DATE_CONFIDENCES = ("high", "medium", "low")
PREVIEW_STATUSES = ("ready", "failed", "unsupported")  # null: the thumb stage has not run
# Which pixels the derivatives came from (OP-027): ``image`` (an ordinary decoder), ``embedded``
# (the JPEG a RAW carries) or ``demosaic`` (LibRaw developed the sensor data). Null: not made yet,
# or made before the column existed.
PREVIEW_SOURCES = ("image", "embedded", "demosaic")
# Outcome of the video proxy (OP-028). ``pending``: probed, proxy not finished. ``ready``: a
# ``video720`` object exists. ``direct``, ``off``
# and ``skipped``: there is none and the ``video`` variant serves the original (``proxy_reason``:
# ``browser_playable``, ``disabled``, ``duration``, ``size`` or ``format``, which means that nothing
# here has a decoder for it). ``failed``: no proxy (reason is the error code) and
# ``video`` answers 404.
PROXY_STATUSES = ("pending", "ready", "direct", "off", "skipped", "failed")
OBJECT_ROLES = (
    "original",
    "thumb256",
    "preview2048",
    "video720",
    "poster",
    "facecrop",
    "thumb_s",
    "thumb_m",
    "tiles",  # the deep-zoom tile pack of a large photo (OP-039, table asset_tiles)
)
KEY_STATES = ("active", "retiring", "retired")
# "uploading": parts accepted. "verifying": assembled, the whole-file hash is computed by an
# ``upload-verify`` job. "complete": an asset (new or an existing duplicate) is linked. "failed":
# invalidated (a part re-sent with different bytes, a hash mismatch, a damaged object).
# "created" and "completing" are kept from schema v1 and not used.
UPLOAD_STATES = (
    "created",
    "uploading",
    "completing",
    "verifying",
    "complete",
    "aborted",
    "expired",
    "failed",
)
UPLOAD_OUTCOMES = ("created", "duplicate")
# Stages are open-ended text: handlers register them in code (``openphotos.jobs.registry``), so a
# new stage needs no migration. "dead" is the dead-letter state (retries exhausted or permanent
# failure); "cancelled" is set by an owner or when an asset goes away.
JOB_STATUSES = ("queued", "running", "succeeded", "dead", "cancelled")


# --- Instance level -------------------------------------------------------------------------


class User(Base):
    """An account. The auth service (Better Auth, ``auth/``) reads and writes this table as its
    ``user`` model; ``display_name`` is Better Auth's ``name``.

    Emails are stored lowercase (Better Auth lowercases them on sign-in). ``banned`` is how the
    admin plugin disables a user; the server treats a banned user as signed out unless
    ``ban_expires`` has passed (as Better Auth does). A trigger from revision 0009 refuses any
    change that would leave no active owner.
    """

    __tablename__ = "users"
    __table_args__ = (
        _in("role", ROLES, "role"),
        _in("library_access", LIBRARY_ACCESS, "library_access"),
        CheckConstraint("email = lower(email)", name="email_lowercase"),
        Index("uq_users_email_lower", text("lower(email)"), unique=True),
    )

    id: Mapped[uuid.UUID] = _pk()
    email: Mapped[str] = mapped_column(Text)
    display_name: Mapped[str] = mapped_column(Text)
    role: Mapped[str] = mapped_column(Text, default="member", server_default="member")
    # Whether a member belongs to the shared library. Owners and admins always do: ask
    # ``openphotos.sharing.library.has_whole_library``, never this column alone.
    library_access: Mapped[str] = mapped_column(
        Text, default="albums", server_default=text("'albums'")
    )
    email_verified: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=text("false")
    )
    image: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = _created_at()
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    banned: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))
    ban_reason: Mapped[str | None] = mapped_column(Text)
    ban_expires: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Session(Base):
    """A Better Auth session. ``token`` is the value inside the signed session cookie.

    The cookie carries ``token.signature`` (HMAC-SHA256 keyed with ``BETTER_AUTH_SECRET``), so a
    token read from this table is not enough to sign in. FastAPI validates sessions against this
    table (``openphotos.auth.session``).
    """

    __tablename__ = "sessions"

    id: Mapped[uuid.UUID] = _pk()
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    token: Mapped[str] = mapped_column(Text, unique=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = _created_at()
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    ip_address: Mapped[str | None] = mapped_column(Text)
    user_agent: Mapped[str | None] = mapped_column(Text)  # shown in Settings
    # Admin plugin column. Impersonation is disabled, so it stays null.
    impersonated_by: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))


class Account(Base):
    """A Better Auth account. Password sign-in is the ``credential`` provider: ``account_id`` is
    the user id and ``password`` the argon2id hash (PHC string). The token columns belong to
    Better Auth's schema and stay empty: there are no social providers."""

    __tablename__ = "accounts"
    __table_args__ = (UniqueConstraint("provider_id", "account_id"),)

    id: Mapped[uuid.UUID] = _pk()
    account_id: Mapped[str] = mapped_column(Text)
    provider_id: Mapped[str] = mapped_column(Text)
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    access_token: Mapped[str | None] = mapped_column(Text)
    refresh_token: Mapped[str | None] = mapped_column(Text)
    id_token: Mapped[str | None] = mapped_column(Text)
    access_token_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    refresh_token_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    scope: Mapped[str | None] = mapped_column(Text)
    password: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = _created_at()
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Verification(Base):
    """Better Auth short-lived values, such as WebAuthn challenges."""

    __tablename__ = "verifications"

    id: Mapped[uuid.UUID] = _pk()
    identifier: Mapped[str] = mapped_column(Text, index=True)
    value: Mapped[str] = mapped_column(Text)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = _created_at()
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class RateLimit(Base):
    """Better Auth rate-limit counters. ``key`` is the client address and the route, or for the
    mails of one account a keyed hash of its address (``auth/src/forgot.ts``)."""

    __tablename__ = "rate_limits"

    id: Mapped[uuid.UUID] = _pk()
    key: Mapped[str] = mapped_column(Text, unique=True)
    count: Mapped[int] = mapped_column(Integer)
    last_request: Mapped[int] = mapped_column(BigInteger)  # Unix milliseconds


class Passkey(Base):
    """A WebAuthn credential (Better Auth passkey plugin, OP-012)."""

    __tablename__ = "passkeys"

    id: Mapped[uuid.UUID] = _pk()
    name: Mapped[str | None] = mapped_column(Text)
    public_key: Mapped[str] = mapped_column(Text)
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    credential_id: Mapped[str] = mapped_column(Text, unique=True)
    counter: Mapped[int] = mapped_column(BigInteger)  # WebAuthn signCount is unsigned 32-bit
    device_type: Mapped[str] = mapped_column(Text)
    backed_up: Mapped[bool] = mapped_column(Boolean)
    transports: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = _created_at()
    aaguid: Mapped[str | None] = mapped_column(Text)


class Jwks(Base):
    """A key that signs the access tokens of connected apps (Better Auth's jwt plugin). The private
    half is encrypted with ``BETTER_AUTH_SECRET``; the server only reads ``public_key`` (a JWK)."""

    __tablename__ = "jwks"

    id: Mapped[uuid.UUID] = _pk()
    public_key: Mapped[str] = mapped_column(Text)
    private_key: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = _created_at()
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    alg: Mapped[str | None] = mapped_column(Text)
    crv: Mapped[str | None] = mapped_column(Text)


# --- Connected apps (docs/design/connecting-agents.md) -----------------------------------------
# The tables of Better Auth's oauth-provider plugin. The auth service writes them; the server reads
# ``jwks`` and ``oauth_consents``, and removes connections. Lists are JSON, as the plugin has them.


def _oauth_client_fk() -> Mapped[str]:
    return mapped_column(
        Text, ForeignKey("oauth_clients.client_id", ondelete="CASCADE"), index=True
    )


def _oauth_session_fk() -> Mapped[uuid.UUID | None]:
    return mapped_column(
        UUID(as_uuid=True), ForeignKey("sessions.id", ondelete="SET NULL"), index=True
    )


class OauthClient(Base):
    """An app that a signed-in person was asked about: what it says about itself, from the document
    at ``client_id``. A row gives the app no access."""

    __tablename__ = "oauth_clients"

    id: Mapped[uuid.UUID] = _pk()
    client_id: Mapped[str] = mapped_column(Text, unique=True)
    client_secret: Mapped[str | None] = mapped_column(Text)
    client_discovery_id: Mapped[str | None] = mapped_column(Text)
    disabled: Mapped[bool | None] = mapped_column(Boolean)
    skip_consent: Mapped[bool | None] = mapped_column(Boolean)
    enable_end_session: Mapped[bool | None] = mapped_column(Boolean)
    subject_type: Mapped[str | None] = mapped_column(Text)
    scopes: Mapped[Any | None] = mapped_column(JSONB)
    client_credentials_scopes: Mapped[Any | None] = mapped_column(JSONB)
    user_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    created_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    name: Mapped[str | None] = mapped_column(Text)
    uri: Mapped[str | None] = mapped_column(Text)
    icon: Mapped[str | None] = mapped_column(Text)
    contacts: Mapped[Any | None] = mapped_column(JSONB)
    tos: Mapped[str | None] = mapped_column(Text)
    policy: Mapped[str | None] = mapped_column(Text)
    software_id: Mapped[str | None] = mapped_column(Text)
    software_version: Mapped[str | None] = mapped_column(Text)
    software_statement: Mapped[str | None] = mapped_column(Text)
    redirect_uris: Mapped[Any] = mapped_column(JSONB)
    post_logout_redirect_uris: Mapped[Any | None] = mapped_column(JSONB)
    backchannel_logout_uri: Mapped[str | None] = mapped_column(Text)
    backchannel_logout_session_required: Mapped[bool | None] = mapped_column(Boolean)
    token_endpoint_auth_method: Mapped[str | None] = mapped_column(Text)
    application_type: Mapped[str | None] = mapped_column(Text)
    jwks: Mapped[str | None] = mapped_column(Text)
    jwks_uri: Mapped[str | None] = mapped_column(Text)
    grant_types: Mapped[Any | None] = mapped_column(JSONB)
    response_types: Mapped[Any | None] = mapped_column(JSONB)
    require_pkce: Mapped[bool | None] = mapped_column(Boolean)
    dpop_bound_access_tokens: Mapped[bool | None] = mapped_column(Boolean)
    reference_id: Mapped[str | None] = mapped_column(Text)
    metadata_: Mapped[Any | None] = mapped_column("metadata", JSONB)


class OauthResource(Base):
    """What tokens are for. One row: this server's ``/mcp``."""

    __tablename__ = "oauth_resources"

    id: Mapped[uuid.UUID] = _pk()
    identifier: Mapped[str] = mapped_column(Text, unique=True)
    name: Mapped[str] = mapped_column(Text)
    access_token_ttl: Mapped[int | None] = mapped_column(Integer)
    refresh_token_ttl: Mapped[int | None] = mapped_column(Integer)
    signing_algorithm: Mapped[str | None] = mapped_column(Text)
    signing_key_id: Mapped[str | None] = mapped_column(Text)
    allowed_scopes: Mapped[Any | None] = mapped_column(JSONB)
    custom_claims: Mapped[Any | None] = mapped_column(JSONB)
    dpop_bound_access_tokens_required: Mapped[bool | None] = mapped_column(Boolean)
    disabled: Mapped[bool | None] = mapped_column(Boolean)
    created_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    policy_version: Mapped[int | None] = mapped_column(Integer)
    metadata_: Mapped[Any | None] = mapped_column("metadata", JSONB)


class OauthClientResource(Base):
    __tablename__ = "oauth_client_resources"
    __table_args__ = (UniqueConstraint("client_id", "resource_id"),)

    id: Mapped[uuid.UUID] = _pk()
    client_id: Mapped[str] = _oauth_client_fk()
    resource_id: Mapped[str] = mapped_column(
        Text, ForeignKey("oauth_resources.identifier", ondelete="CASCADE"), index=True
    )
    metadata_: Mapped[Any | None] = mapped_column("metadata", JSONB)
    created_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class OauthRefreshToken(Base):
    """``token`` is a hash. Every use makes a new row and marks the old one ``rotated_at``."""

    __tablename__ = "oauth_refresh_tokens"

    id: Mapped[uuid.UUID] = _pk()
    token: Mapped[str] = mapped_column(Text, unique=True)
    client_id: Mapped[str] = _oauth_client_fk()
    session_id: Mapped[uuid.UUID | None] = _oauth_session_fk()
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    reference_id: Mapped[str | None] = mapped_column(Text)
    authorization_code_id: Mapped[str | None] = mapped_column(Text, index=True)
    resources: Mapped[Any | None] = mapped_column(JSONB)
    requested_user_info_claims: Mapped[Any | None] = mapped_column(JSONB)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoked: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    rotated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # The answer to the refresh, encrypted, for the same question within half a minute.
    rotation_replay_response: Mapped[str | None] = mapped_column(Text)
    rotation_replay_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    auth_time: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    confirmation: Mapped[Any | None] = mapped_column(JSONB)
    scopes: Mapped[Any] = mapped_column(JSONB)


class OauthAccessToken(Base):
    """Stays empty: the tokens for ``/mcp`` are signed and not stored."""

    __tablename__ = "oauth_access_tokens"

    id: Mapped[uuid.UUID] = _pk()
    token: Mapped[str | None] = mapped_column(Text, unique=True)
    client_id: Mapped[str] = _oauth_client_fk()
    session_id: Mapped[uuid.UUID | None] = _oauth_session_fk()
    user_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    reference_id: Mapped[str | None] = mapped_column(Text)
    authorization_code_id: Mapped[str | None] = mapped_column(Text, index=True)
    resources: Mapped[Any | None] = mapped_column(JSONB)
    requested_user_info_claims: Mapped[Any | None] = mapped_column(JSONB)
    refresh_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("oauth_refresh_tokens.id", ondelete="CASCADE"), index=True
    )
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoked: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    confirmation: Mapped[Any | None] = mapped_column(JSONB)
    scopes: Mapped[Any] = mapped_column(JSONB)


class OauthConsent(Base):
    """A connection: a user, an app and the permissions (``scopes``) given to it. Deleting the row
    ends the access at once: ``/mcp`` reads it with every request. ``last_used_at`` is the
    server's own column."""

    __tablename__ = "oauth_consents"
    __table_args__ = (UniqueConstraint("user_id", "client_id"),)

    id: Mapped[uuid.UUID] = _pk()
    client_id: Mapped[str] = _oauth_client_fk()
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE")
    )
    reference_id: Mapped[str | None] = mapped_column(Text)
    resources: Mapped[Any | None] = mapped_column(JSONB)
    requested_user_info_claims: Mapped[Any | None] = mapped_column(JSONB)
    scopes: Mapped[Any] = mapped_column(JSONB)
    created_at: Mapped[datetime] = _created_at()
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class OauthClientAssertion(Base):
    """Stays empty: only apps without a secret can connect. The ids are not ours, so text."""

    __tablename__ = "oauth_client_assertions"

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class AgentLink(Base):
    """A link to one file for a connected app (``GET /api/agents/files/{token}``), for ten minutes.
    It needs no session, so the token is all there is to guess: 256 random bits, of which only the
    SHA-256 is stored. It goes with the connection, and access is checked again when it is used."""

    __tablename__ = "agent_links"

    id: Mapped[uuid.UUID] = _pk()
    token_hash: Mapped[Blob] = mapped_column(LargeBinary, unique=True)
    connection_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("oauth_consents.id", ondelete="CASCADE"), index=True
    )
    asset_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("assets.id", ondelete="CASCADE"), index=True
    )
    kind: Mapped[str] = mapped_column(Text)  # of ``agents.links.KINDS``
    options: Mapped[Any | None] = mapped_column(JSONB)  # of the kind: the second a clip starts at
    created_at: Mapped[datetime] = _created_at()
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)


class Invite(Base):
    """Single-use link; only the hash of the 256-bit token is stored.

    ``purpose='invite'`` creates a new user with ``role`` (7-day expiry by default).
    ``purpose='reset'`` is a password reset for ``user_id``: made by the owner (24 hours by
    default), or asked for on the sign-in page (one hour, ``created_by`` is the user).
    Expiry and single use are enforced by the auth service (``auth/src/accounts.ts``).
    """

    __tablename__ = "invites"
    __table_args__ = (
        _in("role", ROLES, "role"),
        _in("purpose", INVITE_PURPOSES, "purpose"),
        _in("library_access", LIBRARY_ACCESS, "library_access"),
        CheckConstraint("(purpose = 'reset') = (user_id IS NOT NULL)", name="reset_target"),
    )

    id: Mapped[uuid.UUID] = _pk()
    token_hash: Mapped[Blob] = mapped_column(LargeBinary, unique=True)
    created_by: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE")
    )
    role: Mapped[str] = mapped_column(Text, default="member")
    created_at: Mapped[datetime] = _created_at()
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    used_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL")
    )
    purpose: Mapped[str] = mapped_column(Text, default="invite", server_default="invite")
    # What the new account gets (``User.library_access``). The auth service copies it.
    library_access: Mapped[str] = mapped_column(
        Text, default="albums", server_default=text("'albums'")
    )
    user_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), index=True
    )


class StorageConfig(Base):
    """Bucket connection. One row per instance in v1.0 (enforced by the application)."""

    __tablename__ = "storage_config"

    id: Mapped[uuid.UUID] = _pk()
    provider: Mapped[str] = mapped_column(Text)  # s3, gcs, ...
    bucket: Mapped[str] = mapped_column(Text)
    region: Mapped[str | None] = mapped_column(Text)
    endpoint: Mapped[str | None] = mapped_column(Text)
    path_style: Mapped[bool] = mapped_column(Boolean, default=False)
    # Sealed under K_secrets (openphotos.crypto.sealed, encryption design 2.4); never plaintext.
    credentials_enc: Mapped[Blob | None] = mapped_column(LargeBinary)
    last_check_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = _created_at()
    # OP-016. Key prefix inside the bucket ("" or "a/b/"), non-secret provider options
    # (checksum_mode, credentials_kind, credentials_hint = last four characters of the key id) and
    # the last connection check as JSON (storage.checks.CheckReport.to_json; no secrets).
    key_prefix: Mapped[str] = mapped_column(Text, server_default="")
    options: Mapped[Any] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    last_check_report: Mapped[Any | None] = mapped_column(JSONB)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class SystemKey(Base):
    """The instance system key (database backups), wrapped like a library key."""

    __tablename__ = "system_keys"
    __table_args__ = _key_checks()

    version: Mapped[int] = mapped_column(Integer, primary_key=True)
    master_key_id: Mapped[Blob] = mapped_column(LargeBinary, primary_key=True)  # MKID, 8 bytes
    wrapped_key: Mapped[Blob | None] = mapped_column(LargeBinary)  # 69 bytes
    state: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = _created_at()
    retired_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


BACKUP_KINDS = ("daily", "weekly")


class DbBackup(Base):
    """An encrypted database backup in the bucket (``backups/<id>``, OPHE role ``db_backup``
    under the system key). A convenience index only: restore lists the bucket, never this table.
    """

    __tablename__ = "db_backups"
    __table_args__ = (
        _in("kind", BACKUP_KINDS, "kind"),
        CheckConstraint("length(crypto_header) = 108", name="crypto_header_len"),
        CheckConstraint("bytes >= 0 AND plaintext_bytes >= 0", name="sizes_nonneg"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)  # = object id
    key: Mapped[str] = mapped_column(Text, unique=True)  # bucket key, backups/<id>
    bytes: Mapped[int] = mapped_column(BigInteger)  # ciphertext length in the bucket
    plaintext_bytes: Mapped[int] = mapped_column(BigInteger)  # length of the pg_dump output
    crypto_header: Mapped[Blob] = mapped_column(LargeBinary)  # the 108-byte OPHE header
    kind: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), index=True
    )


class Setting(Base):
    """Feature switches and instance settings, with who and when."""

    __tablename__ = "settings"

    key: Mapped[str] = mapped_column(Text, primary_key=True)
    value: Mapped[Any] = mapped_column(JSONB)
    updated_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL")
    )
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class AuditLog(Base):
    """Security-relevant events. Never photo content. Kept 180 days (pruning is a later job)."""

    __tablename__ = "audit_log"

    id: Mapped[uuid.UUID] = _pk()
    at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), index=True
    )
    actor_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL")
    )
    action: Mapped[str] = mapped_column(Text)
    target: Mapped[str | None] = mapped_column(Text)
    detail: Mapped[Any | None] = mapped_column(JSONB)


# --- Library scoped -------------------------------------------------------------------------


class Library(Base):
    __tablename__ = "libraries"

    id: Mapped[uuid.UUID] = _pk()
    owner_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    name: Mapped[str] = mapped_column(Text)
    # Active library-key version; the wrapped keys themselves are in ``library_keys``.
    key_version: Mapped[int] = mapped_column(Integer, default=1)
    created_at: Mapped[datetime] = _created_at()


class LibraryKey(Base):
    """A library key version wrapped under one master key (``openphotos.crypto.keks``).

    ``master_key_id`` is part of the key so a master-key rotation can insert the new wraps next
    to the old ones in one transaction. ``wrapped_key`` is nulled once the version is retired.
    """

    __tablename__ = "library_keys"
    __table_args__ = _key_checks()

    library_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("libraries.id", ondelete="CASCADE"), primary_key=True
    )
    version: Mapped[int] = mapped_column(Integer, primary_key=True)
    master_key_id: Mapped[Blob] = mapped_column(LargeBinary, primary_key=True)  # MKID, 8 bytes
    wrapped_key: Mapped[Blob | None] = mapped_column(LargeBinary)  # 69 bytes
    state: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = _created_at()
    retired_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Camera(Base):
    __tablename__ = "cameras"
    __table_args__ = (UniqueConstraint("library_id", "make", "model", "lens"),)

    id: Mapped[uuid.UUID] = _pk()
    library_id: Mapped[uuid.UUID] = _library_fk()
    make: Mapped[str] = mapped_column(Text)  # normalized ("NIKON CORPORATION" -> "Nikon")
    model: Mapped[str] = mapped_column(Text)
    lens: Mapped[str] = mapped_column(Text, default="", server_default="")


class Asset(Base):
    __tablename__ = "assets"
    __table_args__ = (
        UniqueConstraint("library_id", "sha256"),
        _in("kind", ASSET_KINDS, "kind"),
        _in("taken_at_source", TAKEN_AT_SOURCES, "taken_at_source"),
        _in("taken_at_confidence", DATE_CONFIDENCES, "taken_at_confidence"),
        CheckConstraint("orientation BETWEEN 1 AND 8", name="orientation"),
        CheckConstraint("length(sha256) = 64", name="sha256_hex"),
        _in("preview_status", PREVIEW_STATUSES, "preview_status"),
        _in("preview_source", PREVIEW_SOURCES, "preview_source"),
        Index("ix_assets_library_id_taken_at_local", "library_id", text("taken_at_local DESC")),
        Index("ix_assets_library_id_trashed_at", "library_id", "trashed_at"),
        Index(
            "ix_assets_trash",
            "library_id",
            text("trashed_at DESC"),
            text("id DESC"),
            postgresql_where=text("trashed_at IS NOT NULL AND purge_requested_at IS NULL"),
        ),
        Index(
            "ix_assets_purge_pending",
            "library_id",
            "purge_requested_at",
            postgresql_where=text("purge_requested_at IS NOT NULL"),
        ),
        # The timeline and favorites orders (OP-030, openphotos.library.listing).
        Index(
            "ix_assets_timeline",
            "library_id",
            text("taken_at_sort DESC"),
            text("id DESC"),
            postgresql_where=text("trashed_at IS NULL"),
        ),
        Index(
            "ix_assets_favorites",
            "library_id",
            text("taken_at_sort DESC"),
            text("id DESC"),
            postgresql_where=text("favorite AND trashed_at IS NULL"),
        ),
        # The other sort orders and the facet filters (OP-036, migration 0019).
        Index(
            "ix_assets_uploaded",
            "library_id",
            text("uploaded_at DESC"),
            text("id DESC"),
            postgresql_where=text("trashed_at IS NULL"),
        ),
        Index(
            "ix_assets_name",
            "library_id",
            text("lower(file_name)"),
            "id",
            postgresql_where=text("trashed_at IS NULL"),
        ),
        Index(
            "ix_assets_size",
            "library_id",
            text("bytes DESC"),
            text("id DESC"),
            postgresql_where=text("trashed_at IS NULL"),
        ),
        Index(
            "ix_assets_camera",
            "library_id",
            "camera_id",
            postgresql_where=text("trashed_at IS NULL AND camera_id IS NOT NULL"),
        ),
        Index(
            "ix_assets_mime",
            "library_id",
            "mime",
            postgresql_where=text("trashed_at IS NULL"),
        ),
        Index(
            "ix_assets_uploaded_by",
            "library_id",
            "uploaded_by",
            postgresql_where=text("trashed_at IS NULL AND uploaded_by IS NOT NULL"),
        ),
        Index(
            "ix_assets_gps",
            "library_id",
            "gps_lat",
            "gps_lon",
            postgresql_where=text(
                "trashed_at IS NULL AND gps_lat IS NOT NULL AND gps_lon IS NOT NULL"
            ),
        ),
        Index(
            "ix_assets_place",
            "library_id",
            "place_id",
            postgresql_where=text("trashed_at IS NULL AND place_id IS NOT NULL"),
        ),
        Index(
            "ix_assets_paired_with",
            "paired_with",
            postgresql_where=text("paired_with IS NOT NULL"),
        ),
    )

    id: Mapped[uuid.UUID] = _pk()
    library_id: Mapped[uuid.UUID] = _library_fk()
    sha256: Mapped[str] = mapped_column(String(64))  # hex of the plaintext original
    file_name: Mapped[str] = mapped_column(Text)
    mime: Mapped[str] = mapped_column(Text)
    kind: Mapped[str] = mapped_column(Text)
    is_raw: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))
    paired_with: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("assets.id", ondelete="SET NULL")
    )
    bytes: Mapped[int] = mapped_column(BigInteger)
    # Dimensions after applying orientation; null until the thumb stage has run.
    width: Mapped[int | None] = mapped_column(Integer)
    height: Mapped[int | None] = mapped_column(Integer)
    duration_ms: Mapped[int | None] = mapped_column(Integer)
    video_codec: Mapped[str | None] = mapped_column(Text)
    has_audio: Mapped[bool | None] = mapped_column(Boolean)
    orientation: Mapped[int | None] = mapped_column(SmallInteger)
    # Wall-clock capture time, stored as read and never converted to UTC (naive timestamp).
    taken_at_local: Mapped[datetime | None] = mapped_column(DateTime(timezone=False))
    tz_offset_min: Mapped[int | None] = mapped_column(Integer)
    taken_at_utc: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    taken_at_source: Mapped[str | None] = mapped_column(Text)
    taken_at_confidence: Mapped[str | None] = mapped_column(Text)
    # The date the metadata stage resolved, kept while ``taken_at_source`` is ``user`` (OP-042):
    # {local, tzOffsetMin, utc, source, confidence}. "Revert to original" restores it.
    taken_at_original: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    uploaded_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    uploaded_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL")
    )
    favorite: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))
    trashed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Set when the user deleted it from the trash (or the retention sweep expired it): the asset
    # is gone for every reader and the ``trash-purge`` job removes its objects, then the row.
    purge_requested_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # The doc's gps object {lat, lon, alt?, source} is flattened into columns for map queries.
    gps_lat: Mapped[float | None] = mapped_column()
    gps_lon: Mapped[float | None] = mapped_column()
    gps_alt: Mapped[float | None] = mapped_column()
    gps_source: Mapped[str | None] = mapped_column(Text)
    # The most specific place of the GPS position (OP-025, ``openphotos.library.place_assign``):
    # a city, or far from one a region or a country; null when there is none, or no GPS.
    # ``place_version`` is the gazetteer and rules that were asked (null: not yet). A trigger
    # (0021) clears both when the position changes, so a stale place is never shown.
    place_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("places.id"))
    place_version: Mapped[str | None] = mapped_column(Text)
    camera_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("cameras.id", ondelete="SET NULL")
    )
    caption: Mapped[str | None] = mapped_column(Text)
    # 64-bit dHash, stored as signed bigint (reinterpret the bits).
    phash: Mapped[int | None] = mapped_column(BigInteger)
    dominant_color: Mapped[Blob | None] = mapped_column(LargeBinary)  # 3 bytes RGB
    # ThumbHash placeholder (about 25 bytes, OP-026): a blurry preview the client shows while the
    # thumbnail loads. Like phash and dominant_color it is derived from content at low resolution.
    thumbhash: Mapped[Blob | None] = mapped_column(LargeBinary)
    # Outcome of the thumb stage: ready, failed (preview_error says why: corrupt, pixel_limit,
    # too_large, timeout, memory, crashed, unsupported) or unsupported (stored as it is:
    # preview_error is raw_undecodable for a RAW LibRaw cannot read, format for a video there is no
    # decoder for, too_large for one there is no room for).
    preview_status: Mapped[str | None] = mapped_column(Text)
    preview_error: Mapped[str | None] = mapped_column(Text)
    preview_source: Mapped[str | None] = mapped_column(Text)
    # Incremented by a trigger (0013) when a user-editable field changes; ``If-Match`` compares it.
    rev: Mapped[int] = mapped_column(Integer, default=1, server_default=text("1"))
    # Maintained by the same trigger: any change to the row.
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    # The timeline key, kept by the trigger: ``taken_at_local``, or until the metadata stage has
    # run the upload time as a UTC wall clock. Never written by the application.
    taken_at_sort: Mapped[datetime] = mapped_column(
        DateTime(timezone=False), server_default=FetchedValue()
    )


PLACE_KINDS = ("country", "region", "city")


class Place(Base):
    """A country, region or city of the gazetteer that some photo on this server is in, with what
    contains it. Public data copied from the bundled file (``openphotos.places``), one set for the
    server. Never list it to a user: that a row exists says someone has a photo there. What a
    user sees comes from their own assets."""

    __tablename__ = "places"
    __table_args__ = (_in("kind", PLACE_KINDS, "kind"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)  # GeoNames id
    kind: Mapped[str] = mapped_column(Text)
    name: Mapped[str] = mapped_column(Text)
    country_code: Mapped[str] = mapped_column(String(2))
    region_id: Mapped[int | None] = mapped_column(Integer)  # of a city that has one
    country_id: Mapped[int | None] = mapped_column(Integer)  # of a city or a region
    lat: Mapped[float] = mapped_column()
    lon: Mapped[float] = mapped_column()


class PlaceName(Base):
    """What a library's owner calls a place of the gazetteer. Theirs alone (07 section 3.4)."""

    __tablename__ = "place_names"
    __table_args__ = (CheckConstraint("length(name) BETWEEN 1 AND 200", name="name_length"),)

    library_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("libraries.id", ondelete="CASCADE"), primary_key=True
    )
    # Not a foreign key: a place can be named before a photo is there.
    place_id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    name: Mapped[str] = mapped_column(Text)


class PersonalPlace(Base):
    """A point and a radius the library's owner named ("Home"). Which photos are in it is worked
    out when asked. Theirs alone: never part of a share."""

    __tablename__ = "personal_places"
    __table_args__ = (
        CheckConstraint("length(name) BETWEEN 1 AND 200", name="name_length"),
        CheckConstraint("lat BETWEEN -90 AND 90 AND lon BETWEEN -180 AND 180", name="position"),
        CheckConstraint("radius_m BETWEEN 25 AND 50000", name="radius"),
    )

    id: Mapped[uuid.UUID] = _pk()
    library_id: Mapped[uuid.UUID] = _library_fk()
    name: Mapped[str] = mapped_column(Text)
    lat: Mapped[float] = mapped_column()
    lon: Mapped[float] = mapped_column()
    radius_m: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[datetime] = _created_at()


class AssetMetadata(Base):
    """Raw tag dump (JSON), kept so fields can be re-derived without reading the bucket."""

    __tablename__ = "asset_metadata"

    asset_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("assets.id", ondelete="CASCADE"), primary_key=True
    )
    library_id: Mapped[uuid.UUID] = _library_fk()
    raw: Mapped[Any] = mapped_column(JSONB)
    parser_version: Mapped[str] = mapped_column(Text)
    # Fields lifted out of the dump for filters and the info panel (OP-025). Dimensions are as
    # stored in the file, before orientation.
    lens: Mapped[str | None] = mapped_column(Text)
    software: Mapped[str | None] = mapped_column(Text)
    exposure_time_s: Mapped[float | None] = mapped_column()
    f_number: Mapped[float | None] = mapped_column()
    iso: Mapped[int | None] = mapped_column(Integer)
    focal_length_mm: Mapped[float | None] = mapped_column()
    focal_length_35mm: Mapped[float | None] = mapped_column()
    gps_direction: Mapped[float | None] = mapped_column()
    # The position the file says, {lat, lon, alt}: "Reset to original" for one the user set
    # (OP-047, ``openphotos.library.locations``). Null without one, and for a photo read before
    # 0024 until its position is first edited.
    gps_original: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True))
    width: Mapped[int | None] = mapped_column(Integer)
    height: Mapped[int | None] = mapped_column(Integer)


class AssetVideo(Base):
    """What ``ffprobe`` found in a video and what became of its proxy (OP-028). Kept apart from
    ``asset_metadata`` because the metadata stage rewrites that row; delivery reads this one."""

    __tablename__ = "asset_videos"
    __table_args__ = (_in("proxy_status", PROXY_STATUSES, "proxy_status"),)

    asset_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("assets.id", ondelete="CASCADE"), primary_key=True
    )
    library_id: Mapped[uuid.UUID] = _library_fk()
    container: Mapped[str | None] = mapped_column(Text)  # ffprobe format_name
    video_profile: Mapped[str | None] = mapped_column(Text)
    pix_fmt: Mapped[str | None] = mapped_column(Text)
    audio_codec: Mapped[str | None] = mapped_column(Text)
    fps: Mapped[float | None] = mapped_column()
    fps_variable: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))
    bitrate_bps: Mapped[int | None] = mapped_column(BigInteger)  # whole file
    rotation: Mapped[int] = mapped_column(SmallInteger, default=0, server_default=text("0"))
    hdr: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))
    proxy_status: Mapped[str] = mapped_column(Text)
    proxy_reason: Mapped[str | None] = mapped_column(Text)
    probed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


STORED_OBJECT_BYTES_COMMENT = "Ciphertext length in the bucket, for storage accounting"


class StoredObject(Base):
    """Source of truth for what is in the bucket; purge deletes by this table."""

    __tablename__ = "stored_objects"
    __table_args__ = (
        _in("role", OBJECT_ROLES, "role"),
        CheckConstraint(
            "format_version <> 1 OR length(crypto_header) = 108", name="crypto_header_len"
        ),
        Index("ix_stored_objects_asset_id_role", "asset_id", "role"),
        # Index-only scans for the storage meter (openphotos.library.usage).
        Index(
            "ix_stored_objects_usage",
            "library_id",
            "role",
            postgresql_include=["bytes"],
        ),
        # For the re-key job (encryption design 5.6).
        Index(
            "ix_stored_objects_library_id_library_key_version",
            "library_id",
            "library_key_version",
        ),
    )

    id: Mapped[uuid.UUID] = _pk()
    library_id: Mapped[uuid.UUID] = _library_fk()
    asset_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("assets.id", ondelete="SET NULL")
    )
    role: Mapped[str] = mapped_column(Text)
    key: Mapped[str] = mapped_column(Text, unique=True)  # object key in the bucket
    bytes: Mapped[int] = mapped_column(BigInteger, comment=STORED_OBJECT_BYTES_COMMENT)
    # The full OPHE header (108 bytes in v1, includes the wrapped data key). Range reads use it
    # as associated data instead of the copy in the bucket (encryption design 3.5).
    crypto_header: Mapped[Blob] = mapped_column(LargeBinary)
    plaintext_bytes: Mapped[int] = mapped_column(BigInteger)
    # Must equal the KEK version in crypto_header.
    library_key_version: Mapped[int] = mapped_column(Integer)
    format_version: Mapped[int] = mapped_column(Integer, default=1, server_default=text("1"))
    created_at: Mapped[datetime] = _created_at()


LOCATION_VERDICTS = ("clean", "patched", "unsafe")


class AssetLocationPlan(Base):
    """How to send an original without its location (OP-063, ``openphotos.media.scrub``).

    ``clean``: there is nothing to take out. ``patched``: ``patches`` (compressed; ``scrub.encode``)
    says which bytes to overwrite while the original is streamed. ``unsafe``: it cannot be done
    with certainty (``reason``, for logs and support). A row made by another ``version`` of the
    scrubber is made again. The original itself is never changed. Rows exist only for photos in
    shared albums.
    """

    __tablename__ = "asset_location_plans"
    __table_args__ = (
        _in("verdict", LOCATION_VERDICTS, "verdict"),
        CheckConstraint("(verdict = 'patched') = (patches IS NOT NULL)", name="patches"),
    )

    asset_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("assets.id", ondelete="CASCADE"), primary_key=True
    )
    library_id: Mapped[uuid.UUID] = _library_fk()
    version: Mapped[int] = mapped_column(Integer)
    verdict: Mapped[str] = mapped_column(Text)
    patches: Mapped[Blob | None] = mapped_column(LargeBinary)
    reason: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = _created_at()


TILE_FORMATS = ("webp", "jpeg")


class AssetTile(Base):
    """The deep-zoom pyramid of a large photo (OP-039, ``openphotos.jobs.tiles``).

    The tiles live in one encrypted object, the pack (``stored_objects`` row with role
    ``tiles``); this row says how to find a tile in it. ``offsets`` is the pack index of
    ``openphotos.media.pyramid``: ``count + 1`` big-endian u32 offsets into the pack plaintext,
    tiles in canonical order. Deleting the pack's row (purge, a newer pyramid) deletes this one.
    A re-key (OP-067) that copies the pack must point ``object_id`` at the copy; the plaintext and
    so the offsets do not change.
    """

    __tablename__ = "asset_tiles"
    __table_args__ = (
        _in("format", TILE_FORMATS, "format"),
        _in("source", PREVIEW_SOURCES, "source"),
        CheckConstraint("width > 0 AND height > 0", name="size_positive"),
        CheckConstraint("tile_size > 0 AND overlap >= 0", name="tiling"),
    )

    asset_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("assets.id", ondelete="CASCADE"), primary_key=True
    )
    library_id: Mapped[uuid.UUID] = _library_fk()
    object_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("stored_objects.id", ondelete="CASCADE"),
        unique=True,
    )
    width: Mapped[int] = mapped_column(Integer)  # of the tiled picture (the top level)
    height: Mapped[int] = mapped_column(Integer)
    tile_size: Mapped[int] = mapped_column(SmallInteger)
    overlap: Mapped[int] = mapped_column(SmallInteger)
    format: Mapped[str] = mapped_column(Text)
    source: Mapped[str] = mapped_column(Text)  # image, embedded or demosaic
    offsets: Mapped[Blob] = mapped_column(LargeBinary)
    version: Mapped[str] = mapped_column(Text)  # the ``tiles`` handler version that made it
    created_at: Mapped[datetime] = _created_at()


class Upload(Base):
    """Resumable upload session (OP-023, encryption design 7.1); survives 7 days.

    ``crypto_header`` is the OPHE header of the object being written: it holds the session's data
    key wrapped under the library key (``library_key_version``). The data key is never stored
    unwrapped. ``part_size`` and ``bytes`` fix the chunk grid and never change.
    ``bucket_layout`` says how the ciphertext is cut into the bucket's parts: 1, as the client's
    parts are (the first is 108 bytes longer); 2, into equal parts (``PartPlan.equal_parts``).
    """

    __tablename__ = "uploads"
    __table_args__ = (
        _in("state", UPLOAD_STATES, "state"),
        _in("kind", ASSET_KINDS, "kind"),
        _in("outcome", UPLOAD_OUTCOMES, "outcome"),
        CheckConstraint("received_bytes >= 0", name="received_bytes_nonneg"),
        CheckConstraint("bytes >= 0 AND received_bytes <= bytes", name="bytes_range"),
        CheckConstraint("length(crypto_header) = 108", name="crypto_header_len"),
        CheckConstraint("part_size > 0 AND mod(part_size, 65536) = 0", name="part_size_chunks"),
        CheckConstraint("part_count BETWEEN 1 AND 10000", name="part_count_range"),
        CheckConstraint("declared_sha256 ~ '^[0-9a-f]{64}$'", name="declared_sha256_hex"),
        CheckConstraint("sha256 ~ '^[0-9a-f]{64}$'", name="sha256_hex"),
        CheckConstraint(
            "(state = 'complete') = (outcome IS NOT NULL)", name="outcome_when_complete"
        ),
        Index("ix_uploads_user_id_state", "user_id", "state"),
        Index("ix_uploads_state_expires_at", "state", "expires_at"),
        Index(
            "ix_uploads_library_id_cleanup",
            "library_id",
            postgresql_where=text(
                "cleaned_at IS NULL AND state IN ('aborted', 'expired', 'failed')"
            ),
        ),
    )

    id: Mapped[uuid.UUID] = _pk()
    library_id: Mapped[uuid.UUID] = _library_fk()
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE")
    )
    file_name: Mapped[str] = mapped_column(Text)
    bytes: Mapped[int] = mapped_column(BigInteger)  # declared plaintext length
    received_bytes: Mapped[int] = mapped_column(BigInteger, default=0, server_default=text("0"))
    client_modified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    multipart_id: Mapped[str | None] = mapped_column(Text)
    state: Mapped[str] = mapped_column(Text, default="created")
    created_at: Mapped[datetime] = _created_at()
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    # OP-023
    mime: Mapped[str] = mapped_column(Text)  # canonical type for the extension
    kind: Mapped[str] = mapped_column(Text)
    is_raw: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))
    object_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), unique=True)
    object_key: Mapped[str] = mapped_column(Text, unique=True)
    crypto_header: Mapped[Blob] = mapped_column(LargeBinary)
    library_key_version: Mapped[int] = mapped_column(Integer)
    part_size: Mapped[int] = mapped_column(Integer)
    part_count: Mapped[int] = mapped_column(Integer)
    bucket_layout: Mapped[int] = mapped_column(SmallInteger, default=1, server_default=text("1"))
    declared_sha256: Mapped[str | None] = mapped_column(String(64))  # from the client, optional
    sha256: Mapped[str | None] = mapped_column(String(64))  # computed by the server
    capture_hints: Mapped[Any] = mapped_column(
        JSONB, default=dict, server_default=text("'{}'::jsonb")
    )
    asset_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("assets.id", ondelete="SET NULL")
    )
    outcome: Mapped[str | None] = mapped_column(Text)
    failure: Mapped[str | None] = mapped_column(Text)  # part_mismatch, hash_mismatch, ...
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # When the multipart upload and any assembled object no asset uses were removed.
    cleaned_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class UploadPart(Base):
    """The write-ahead record of one part (encryption design 7.1 item 3).

    ``sha256`` and ``plaintext_bytes`` are inserted, first writer wins, and committed **before**
    the part is encrypted; they never change. A part whose bytes differ from its record is never
    encrypted, which is what keeps a chunk nonce from being used with two plaintexts. ``etag`` is
    set once the encrypted part is in the bucket, and with it ``carry``: the end of the part's
    ciphertext (at most 108 bytes) that belongs to the next part in the bucket.
    """

    __tablename__ = "upload_parts"
    __table_args__ = (
        CheckConstraint("part_number BETWEEN 1 AND 10000", name="part_number_range"),
        CheckConstraint("length(sha256) = 32", name="sha256_len"),
        CheckConstraint("plaintext_bytes >= 0", name="plaintext_bytes_nonneg"),
    )

    upload_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("uploads.id", ondelete="CASCADE"), primary_key=True
    )
    part_number: Mapped[int] = mapped_column(Integer, primary_key=True)
    library_id: Mapped[uuid.UUID] = _library_fk()
    sha256: Mapped[Blob] = mapped_column(LargeBinary)  # plaintext SHA-256, 32 bytes
    plaintext_bytes: Mapped[int] = mapped_column(Integer)
    etag: Mapped[str | None] = mapped_column(Text)
    ciphertext_bytes: Mapped[int | None] = mapped_column(Integer)  # of the part in the bucket
    carry: Mapped[Blob | None] = mapped_column(LargeBinary)
    hashed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    stored_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Job(Base):
    """Job queue row, claimed with SELECT ... FOR UPDATE SKIP LOCKED. One per asset per stage."""

    __tablename__ = "jobs"
    __table_args__ = (
        CheckConstraint("stage ~ '^[a-z][a-z0-9-]*$'", name="stage_format"),
        Index(
            "ix_jobs_lease",
            "lease_expires_at",
            postgresql_where=text("status = 'running'"),
        ),
        _in("status", JOB_STATUSES, "status"),
        Index(
            "uq_jobs_asset_id_stage",
            "asset_id",
            "stage",
            unique=True,
            postgresql_where=text("asset_id IS NOT NULL"),
        ),
        Index("ix_jobs_claim", "status", "priority", "run_after"),
    )

    id: Mapped[uuid.UUID] = _pk()
    library_id: Mapped[uuid.UUID] = _library_fk()
    asset_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("assets.id", ondelete="CASCADE")
    )
    stage: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text, default="queued", server_default="queued")
    priority: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    # Version of the handler (or model) that produced the result; see ``openphotos.jobs``.
    model_version: Mapped[str | None] = mapped_column(Text)
    payload: Mapped[Any] = mapped_column(JSONB, default=dict, server_default=text("'{}'::jsonb"))
    # ``attempts`` counts claims; the job is dead once it has been claimed ``max_attempts`` times.
    attempts: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    max_attempts: Mapped[int] = mapped_column(Integer, default=4, server_default=text("4"))
    error: Mapped[str | None] = mapped_column(Text)
    run_after: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    # Lease for crash recovery (default 10 minutes, 2 hours for video).
    locked_by: Mapped[str | None] = mapped_column(Text)
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = _created_at()
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


ALBUM_KINDS = ("manual",)


class Album(Base):
    """A manual album (OP-030). Membership is ``album_assets``; see ``SmartAlbum`` for filters."""

    __tablename__ = "albums"
    __table_args__ = (
        _in("kind", ALBUM_KINDS, "kind"),
        CheckConstraint("length(name) BETWEEN 1 AND 200", name="name_length"),
    )

    id: Mapped[uuid.UUID] = _pk()
    library_id: Mapped[uuid.UUID] = _library_fk()
    name: Mapped[str] = mapped_column(Text)
    kind: Mapped[str] = mapped_column(Text, default="manual", server_default="manual")
    # Chosen by the user; when null (or trashed) the newest photo in the album is the cover.
    cover_asset_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("assets.id", ondelete="SET NULL")
    )
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL")
    )
    created_at: Mapped[datetime] = _created_at()
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class SmartAlbum(Base):
    """A filter with a name (OP-066, ``openphotos.api.smart_albums``). Not a kind of ``Album``:
    what shares, exports or counts albums works on that table, and this is never shared."""

    __tablename__ = "smart_albums"
    __table_args__ = (CheckConstraint("length(name) BETWEEN 1 AND 200", name="name_length"),)

    id: Mapped[uuid.UUID] = _pk()
    library_id: Mapped[uuid.UUID] = _library_fk()
    name: Mapped[str] = mapped_column(Text)
    filter: Mapped[dict[str, Any]] = mapped_column(JSONB)  # the set fields of ``FilterBody``
    sort: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = _created_at()
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Tag(Base):
    """A user's own word for some of their photos (``openphotos.library.tags``). A name is there
    once, however it is written. It stays when it is on no photo any more, until it is deleted."""

    __tablename__ = "tags"
    __table_args__ = (
        CheckConstraint("length(name) BETWEEN 1 AND 200", name="name_length"),
        Index("uq_tags_library_id_name", "library_id", text("lower(name)"), unique=True),
    )

    id: Mapped[uuid.UUID] = _pk()
    library_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("libraries.id", ondelete="CASCADE")
    )
    name: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = _created_at()


class AssetTag(Base):
    """A tag on a photo. ``library_id`` is that of both: nobody tags the photos of others."""

    __tablename__ = "asset_tags"

    asset_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("assets.id", ondelete="CASCADE"), primary_key=True
    )
    tag_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("tags.id", ondelete="CASCADE"), primary_key=True, index=True
    )
    library_id: Mapped[uuid.UUID] = _library_fk()
    added_at: Mapped[datetime] = _created_at()


class SuggestedWord(Base):
    """What a user has said about a word that is suggested as a tag (``openphotos.ml.suggest``):
    that it is switched off, or which of their tags it has become."""

    __tablename__ = "suggested_words"

    library_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("libraries.id", ondelete="CASCADE"), primary_key=True
    )
    word: Mapped[str] = mapped_column(Text, primary_key=True)  # its key in ``tag_words.json``
    off: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))
    tag_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("tags.id", ondelete="SET NULL"), index=True
    )


class TagRefusal(Base):
    """The user said no to a word for a photo (``openphotos.ml.suggest``). Not suggested again."""

    __tablename__ = "tag_refusals"

    asset_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("assets.id", ondelete="CASCADE"), primary_key=True
    )
    word: Mapped[str] = mapped_column(Text, primary_key=True)
    library_id: Mapped[uuid.UUID] = _library_fk()


class AlbumAsset(Base):
    __tablename__ = "album_assets"

    album_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("albums.id", ondelete="CASCADE"), primary_key=True
    )
    asset_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("assets.id", ondelete="CASCADE"),
        primary_key=True,
        index=True,
    )
    library_id: Mapped[uuid.UUID] = _library_fk()
    added_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    # The manual order (openphotos.library.order); null until something is moved.
    position: Mapped[Decimal | None] = mapped_column(Numeric)


class SimilarReview(Base):
    """A photo the user kept when reviewing look-alikes (OP-066, ``openphotos.library.similar``).
    Those kept together share a ``review_id``. Not a column of the asset: it changes nothing about
    the photo, so it does not touch its revision or the change feed."""

    __tablename__ = "similar_reviews"

    asset_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("assets.id", ondelete="CASCADE"), primary_key=True
    )
    library_id: Mapped[uuid.UUID] = _library_fk()
    review_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    reviewed_at: Mapped[datetime] = _created_at()


CHANGE_ENTITIES = ("asset", "album")
CHANGE_OPS = ("upsert", "delete")


class LibrarySequence(Base):
    """Each library's last change number. Written only by the ``op_record_change`` trigger."""

    __tablename__ = "library_sequences"

    library_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("libraries.id", ondelete="CASCADE"), primary_key=True
    )
    last_seq: Mapped[int] = mapped_column(BigInteger, server_default=text("0"))


class LibraryChange(Base):
    """The latest change to each asset or album, numbered per library (sync and live updates).

    Written at commit time by deferred triggers (migration 0013), so numbers follow commit order
    within a library. ``op`` is ``delete`` for an asset that is gone or in the trash and for a
    deleted album: these rows are the tombstones a client needs to drop what it holds.
    """

    __tablename__ = "library_changes"
    __table_args__ = (
        _in("entity", CHANGE_ENTITIES, "entity"),
        _in("op", CHANGE_OPS, "op"),
        Index("ix_library_changes_library_id_seq", "library_id", "seq"),
    )

    library_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("libraries.id", ondelete="CASCADE"), primary_key=True
    )
    entity: Mapped[str] = mapped_column(Text, primary_key=True)
    entity_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    op: Mapped[str] = mapped_column(Text)
    seq: Mapped[int] = mapped_column(BigInteger)
    changed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


SHARE_ROLES = ("viewer", "contributor")


def _off() -> Mapped[bool]:
    return mapped_column(Boolean, default=False, server_default=text("false"))


class AlbumShare(Base):
    """An album shared with one person by email (SHR-5; server/README.md "Album sharing").

    ``email`` is normalised (trimmed, lowercase). ``user_id`` is the recipient's account: null
    while the share is pending (nobody has that email yet), set once the person signs up through
    the invite in ``invite_id`` (the auth service attaches every pending share for the email in
    the same transaction) or when the album's owner shares again after the account exists.
    Revoking deletes the row. ``library_id`` is the album's library (the owner's).

    Location (OP-063; ``openphotos.sharing.location``). ``include_location`` is the owner's choice
    for this person: they see where the owner's photos were taken, and get the owner's files as
    they are. ``send_uncleaned``: they also get the owner's files whose location cannot be taken
    out. ``own_location`` and ``own_uncleaned`` are this person's own two choices about the photos
    they added to the album, for everyone in it.
    """

    __tablename__ = "album_shares"
    __table_args__ = (
        _in("role", SHARE_ROLES, "role"),
        CheckConstraint("email = lower(btrim(email))", name="email_normalised"),
        CheckConstraint("length(email) BETWEEN 3 AND 320", name="email_length"),
        CheckConstraint("(user_id IS NULL) = (accepted_at IS NULL)", name="accepted"),
        UniqueConstraint("album_id", "email"),
        Index("ix_album_shares_email_pending", "email", postgresql_where=text("user_id IS NULL")),
    )

    id: Mapped[uuid.UUID] = _pk()
    album_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("albums.id", ondelete="CASCADE")
    )
    library_id: Mapped[uuid.UUID] = _library_fk()
    email: Mapped[str] = mapped_column(Text)
    user_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    role: Mapped[str] = mapped_column(Text, default="viewer", server_default="viewer")
    invite_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("invites.id", ondelete="SET NULL"), index=True
    )
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL")
    )
    created_at: Mapped[datetime] = _created_at()
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    accepted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    include_location: Mapped[bool] = _off()
    send_uncleaned: Mapped[bool] = _off()
    own_location: Mapped[bool] = _off()
    own_uncleaned: Mapped[bool] = _off()


class DownloadLink(Base):
    """A short-lived link to a ZIP download (``GET /api/downloads/{token}``), so a browser can
    download natively. Only the SHA-256 of the token is stored; the link also needs the session
    of ``user_id``, and access is checked again when it is used."""

    __tablename__ = "download_links"
    __table_args__ = (
        CheckConstraint("(album_id IS NULL) <> (asset_ids IS NULL)", name="one_scope"),
    )

    id: Mapped[uuid.UUID] = _pk()
    token_hash: Mapped[Blob] = mapped_column(LargeBinary, unique=True)
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    album_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("albums.id", ondelete="CASCADE")
    )
    asset_ids: Mapped[list[uuid.UUID] | None] = mapped_column(ARRAY(UUID(as_uuid=True)))
    created_at: Mapped[datetime] = _created_at()
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)


FACE_ASSIGNERS = ("auto", "user")
ML_FEATURES = ("search", "people", "text")
ML_STATES = ("preparing", "indexing", "idle", "needs_ok", "failed")


class AssetVector(Base):
    """What a picture shows, as a vector (docs/design/search-and-people.md, section 4).

    ``vector_enc`` is sealed (``openphotos.crypto.vectors``). ``part`` counts the frames of a video.
    To replace a vector, delete the row and insert a new one: a higher ``seq`` is how the api finds
    what changed. Backups have the table without its rows.
    """

    __tablename__ = "asset_vectors"
    __table_args__ = (
        CheckConstraint("part BETWEEN 0 AND 2", name="part"),
        Index("ix_asset_vectors_library_id_seq", "library_id", "seq"),
    )

    asset_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("assets.id", ondelete="CASCADE"), primary_key=True
    )
    part: Mapped[int] = mapped_column(
        SmallInteger, primary_key=True, default=0, server_default=text("0")
    )
    library_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("libraries.id", ondelete="CASCADE")
    )
    model: Mapped[str] = mapped_column(Text)
    vector_enc: Mapped[Blob] = mapped_column(LargeBinary)
    seq: Mapped[int] = mapped_column(BigInteger, Identity())


class AssetText(Base):
    """What was read in a photo (``openphotos.ml.photo_text``).

    ``text_enc`` is sealed like a vector; null: it was looked at, and there is no text. To replace a
    text, delete the row and insert a new one, as with ``AssetVector``. Backups have the table
    without its rows.
    """

    __tablename__ = "asset_texts"
    __table_args__ = (Index("ix_asset_texts_library_id_seq", "library_id", "seq"),)

    asset_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("assets.id", ondelete="CASCADE"), primary_key=True
    )
    library_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("libraries.id", ondelete="CASCADE")
    )
    model: Mapped[str] = mapped_column(Text)
    text_enc: Mapped[Blob | None] = mapped_column(LargeBinary)
    seq: Mapped[int] = mapped_column(BigInteger, Identity())


class Person(Base):
    """A group of faces in one library. Without a name nobody has said yet who it is."""

    __tablename__ = "people"
    __table_args__ = (
        CheckConstraint("length(name) BETWEEN 1 AND 200", name="name_length"),
        Index(
            "uq_people_library_id_name",
            "library_id",
            text("lower(name)"),
            unique=True,
            postgresql_where=text("name IS NOT NULL"),
        ),
    )

    id: Mapped[uuid.UUID] = _pk()
    library_id: Mapped[uuid.UUID] = _library_fk()
    name: Mapped[str | None] = mapped_column(Text)
    hidden: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))
    cover_face_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        # The two tables point at each other: this constraint is added when both exist.
        ForeignKey(
            "faces.id",
            ondelete="SET NULL",
            use_alter=True,
            name="fk_people_cover_face_id_faces",
        ),
        index=True,
    )
    created_at: Mapped[datetime] = _created_at()
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class Face(Base):
    """A face in a photo, or in frame ``frame`` of a video.

    ``box`` is x, y, width and height as fractions of the upright picture. ``assigned_by`` says
    whether the server or a user chose the person. ``forgotten_at``: a user said that this is not a
    face; the row stays, without vector and picture, so that it is not found again.
    """

    __tablename__ = "faces"
    __table_args__ = (
        _in("assigned_by", FACE_ASSIGNERS, "assigned_by"),
        CheckConstraint("cardinality(box) = 4 AND 0 <= ALL (box) AND 1 >= ALL (box)", name="box"),
        CheckConstraint("frame BETWEEN 0 AND 2", name="frame"),
        Index("ix_faces_library_id_person_id", "library_id", "person_id"),
    )

    id: Mapped[uuid.UUID] = _pk()
    library_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("libraries.id", ondelete="CASCADE")
    )
    asset_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("assets.id", ondelete="CASCADE"), index=True
    )
    person_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("people.id", ondelete="SET NULL"), index=True
    )
    assigned_by: Mapped[str | None] = mapped_column(Text)
    box: Mapped[list[float]] = mapped_column(ARRAY(REAL))
    frame: Mapped[int] = mapped_column(SmallInteger, default=0, server_default=text("0"))
    score: Mapped[float] = mapped_column(REAL)
    quality: Mapped[float] = mapped_column(REAL)
    # The face picture, a ``facecrop`` object of the same asset.
    crop_object_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("stored_objects.id", ondelete="SET NULL"), index=True
    )
    forgotten_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = _created_at()


class FaceVector(Base):
    """What a face looks like, as a sealed vector: biometric data. Like the rows of
    ``AssetVector`` it is not in backups."""

    __tablename__ = "face_vectors"
    __table_args__ = (Index("ix_face_vectors_library_id_seq", "library_id", "seq"),)

    face_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("faces.id", ondelete="CASCADE"), primary_key=True
    )
    library_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("libraries.id", ondelete="CASCADE")
    )
    model: Mapped[str] = mapped_column(Text)
    vector_enc: Mapped[Blob] = mapped_column(LargeBinary)
    seq: Mapped[int] = mapped_column(BigInteger, Identity())


class FaceNotPerson(Base):
    """A user said that this face is not that person."""

    __tablename__ = "face_not_person"

    face_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("faces.id", ondelete="CASCADE"), primary_key=True
    )
    person_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("people.id", ondelete="CASCADE"),
        primary_key=True,
        index=True,
    )
    library_id: Mapped[uuid.UUID] = _library_fk()


class PeopleApart(Base):
    """A user said that these two are not the same person. The smaller id is ``person_a``."""

    __tablename__ = "people_apart"
    __table_args__ = (CheckConstraint("person_a < person_b", name="order"),)

    person_a: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("people.id", ondelete="CASCADE"), primary_key=True
    )
    person_b: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("people.id", ondelete="CASCADE"),
        primary_key=True,
        index=True,
    )
    library_id: Mapped[uuid.UUID] = _library_fk()


class PeopleMerge(Base):
    """What a merge changed, for the minute in which it can be undone (``openphotos.ml.people``).
    Not in backups, and deleted soon after."""

    __tablename__ = "people_merges"

    id: Mapped[uuid.UUID] = _pk()
    library_id: Mapped[uuid.UUID] = _library_fk()
    target_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("people.id", ondelete="CASCADE"), index=True
    )
    before: Mapped[dict[str, Any]] = mapped_column(JSONB)
    created_at: Mapped[datetime] = _created_at()


class MlProgress(Base):
    """How far the indexing of one feature is, and what it cost (``openphotos.ml.progress``).

    ``seconds`` and ``cpu_seconds`` belong to the ``items_timed``; ``cost_usd`` also has the time
    for preparing the models, and is null where the server does not know its price. The rest may
    cost up to ``allowance_usd`` before the owner is asked.
    """

    __tablename__ = "ml_progress"
    __table_args__ = (
        _in("feature", ML_FEATURES, "feature"),
        _in("state", ML_STATES, "state"),
    )

    feature: Mapped[str] = mapped_column(Text, primary_key=True)
    state: Mapped[str] = mapped_column(Text)
    items_timed: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    seconds: Mapped[float] = mapped_column(Double, default=0.0, server_default=text("0"))
    cpu_seconds: Mapped[float] = mapped_column(Double, default=0.0, server_default=text("0"))
    cost_usd: Mapped[float | None] = mapped_column(Double)
    allowance_usd: Mapped[float] = mapped_column(Double, default=1.0, server_default=text("1"))
    last_error: Mapped[str | None] = mapped_column(Text)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
