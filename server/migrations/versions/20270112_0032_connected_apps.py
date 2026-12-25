"""Connected apps: the tables of Better Auth's OAuth provider, and links to one file.

Revision ID: 0032
Revises: 0030
Create Date: 2027-01-12

docs/design/connecting-agents.md. New tables only; no existing row is read or changed. Downgrading
disconnects every app.
"""

from collections.abc import Sequence
from typing import Any

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0032"
down_revision: str | None = "0030"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

UUID = postgresql.UUID(as_uuid=True)
JSONB = postgresql.JSONB()


def _col(name: str, type_: sa.types.TypeEngine[Any] | None = None) -> sa.Column[Any]:
    return sa.Column(name, type_ if type_ is not None else sa.Text(), nullable=True)


def _req(name: str, type_: sa.types.TypeEngine[Any] | None = None) -> sa.Column[Any]:
    return sa.Column(name, type_ if type_ is not None else sa.Text(), nullable=False)


def _flag(name: str) -> sa.Column[Any]:
    return _col(name, sa.Boolean())


def _json(name: str) -> sa.Column[Any]:
    return _col(name, JSONB)


def _time(name: str) -> sa.Column[Any]:
    return _col(name, sa.DateTime(timezone=True))


def _now(name: str) -> sa.Column[Any]:
    return sa.Column(
        name, sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
    )


def _pk(table: str) -> sa.PrimaryKeyConstraint:
    return sa.PrimaryKeyConstraint("id", name=op.f(f"pk_{table}"))


def _fk(
    table: str, column: str, to: str, target: str = "id", ondelete: str = "CASCADE"
) -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint(
        [column],
        [f"{to}.{target}"],
        name=op.f(f"fk_{table}_{column}_{to}"),
        ondelete=ondelete,
    )


def _unique(table: str, *columns: str) -> sa.UniqueConstraint:
    return sa.UniqueConstraint(*columns, name=op.f(f"uq_{table}_{'_'.join(columns)}"))


def _index(table: str, *columns: str) -> None:
    for column in columns:
        op.create_index(op.f(f"ix_{table}_{column}"), table, [column])


def upgrade() -> None:
    op.create_table(
        "jwks",
        _req("id", UUID),
        _req("public_key"),
        _req("private_key"),
        _now("created_at"),
        _time("expires_at"),
        _col("alg"),
        _col("crv"),
        _pk("jwks"),
    )

    op.create_table(
        "oauth_clients",
        _req("id", UUID),
        _req("client_id"),
        _col("client_secret"),
        _col("client_discovery_id"),
        _flag("disabled"),
        _flag("skip_consent"),
        _flag("enable_end_session"),
        _col("subject_type"),
        _json("scopes"),
        _json("client_credentials_scopes"),
        _col("user_id", UUID),
        _time("created_at"),
        _time("updated_at"),
        _col("name"),
        _col("uri"),
        _col("icon"),
        _json("contacts"),
        _col("tos"),
        _col("policy"),
        _col("software_id"),
        _col("software_version"),
        _col("software_statement"),
        _req("redirect_uris", JSONB),
        _json("post_logout_redirect_uris"),
        _col("backchannel_logout_uri"),
        _flag("backchannel_logout_session_required"),
        _col("token_endpoint_auth_method"),
        _col("application_type"),
        _col("jwks"),
        _col("jwks_uri"),
        _json("grant_types"),
        _json("response_types"),
        _flag("require_pkce"),
        _flag("dpop_bound_access_tokens"),
        _col("reference_id"),
        _json("metadata"),
        _fk("oauth_clients", "user_id", "users"),
        _pk("oauth_clients"),
        _unique("oauth_clients", "client_id"),
    )
    _index("oauth_clients", "user_id")

    op.create_table(
        "oauth_resources",
        _req("id", UUID),
        _req("identifier"),
        _req("name"),
        _col("access_token_ttl", sa.Integer()),
        _col("refresh_token_ttl", sa.Integer()),
        _col("signing_algorithm"),
        _col("signing_key_id"),
        _json("allowed_scopes"),
        _json("custom_claims"),
        _flag("dpop_bound_access_tokens_required"),
        _flag("disabled"),
        _time("created_at"),
        _time("updated_at"),
        _col("policy_version", sa.Integer()),
        _json("metadata"),
        _pk("oauth_resources"),
        _unique("oauth_resources", "identifier"),
    )

    op.create_table(
        "oauth_client_resources",
        _req("id", UUID),
        _req("client_id"),
        _req("resource_id"),
        _json("metadata"),
        _time("created_at"),
        _fk("oauth_client_resources", "client_id", "oauth_clients", "client_id"),
        _fk("oauth_client_resources", "resource_id", "oauth_resources", "identifier"),
        _pk("oauth_client_resources"),
        _unique("oauth_client_resources", "client_id", "resource_id"),
    )
    _index("oauth_client_resources", "client_id", "resource_id")

    op.create_table(
        "oauth_refresh_tokens",
        _req("id", UUID),
        _req("token"),
        _req("client_id"),
        _col("session_id", UUID),
        _req("user_id", UUID),
        _col("reference_id"),
        _col("authorization_code_id"),
        _json("resources"),
        _json("requested_user_info_claims"),
        _time("expires_at"),
        _time("created_at"),
        _time("revoked"),
        _time("rotated_at"),
        _col("rotation_replay_response"),
        _time("rotation_replay_expires_at"),
        _time("auth_time"),
        _json("confirmation"),
        _req("scopes", JSONB),
        _fk("oauth_refresh_tokens", "client_id", "oauth_clients", "client_id"),
        _fk("oauth_refresh_tokens", "session_id", "sessions", ondelete="SET NULL"),
        _fk("oauth_refresh_tokens", "user_id", "users"),
        _pk("oauth_refresh_tokens"),
        _unique("oauth_refresh_tokens", "token"),
    )
    _index("oauth_refresh_tokens", "client_id", "session_id", "user_id", "authorization_code_id")

    op.create_table(
        "oauth_access_tokens",
        _req("id", UUID),
        _col("token"),
        _req("client_id"),
        _col("session_id", UUID),
        _col("user_id", UUID),
        _col("reference_id"),
        _col("authorization_code_id"),
        _json("resources"),
        _json("requested_user_info_claims"),
        _col("refresh_id", UUID),
        _time("expires_at"),
        _time("created_at"),
        _time("revoked"),
        _json("confirmation"),
        _req("scopes", JSONB),
        _fk("oauth_access_tokens", "client_id", "oauth_clients", "client_id"),
        _fk("oauth_access_tokens", "session_id", "sessions", ondelete="SET NULL"),
        _fk("oauth_access_tokens", "user_id", "users"),
        _fk("oauth_access_tokens", "refresh_id", "oauth_refresh_tokens"),
        _pk("oauth_access_tokens"),
        _unique("oauth_access_tokens", "token"),
    )
    _index(
        "oauth_access_tokens",
        "client_id",
        "session_id",
        "user_id",
        "authorization_code_id",
        "refresh_id",
    )

    op.create_table(
        "oauth_consents",
        _req("id", UUID),
        _req("client_id"),
        _req("user_id", UUID),
        _col("reference_id"),
        _json("resources"),
        _json("requested_user_info_claims"),
        _req("scopes", JSONB),
        _now("created_at"),
        _now("updated_at"),
        _time("last_used_at"),
        _fk("oauth_consents", "client_id", "oauth_clients", "client_id"),
        _fk("oauth_consents", "user_id", "users"),
        _pk("oauth_consents"),
        _unique("oauth_consents", "user_id", "client_id"),
    )
    _index("oauth_consents", "client_id")

    op.create_table(
        "oauth_client_assertions",
        _req("id"),
        _req("expires_at", sa.DateTime(timezone=True)),
        _pk("oauth_client_assertions"),
    )

    op.create_table(
        "agent_links",
        _req("id", UUID),
        _req("token_hash", sa.LargeBinary()),
        _req("connection_id", UUID),
        _req("asset_id", UUID),
        _req("kind"),
        _json("options"),
        _now("created_at"),
        _req("expires_at", sa.DateTime(timezone=True)),
        _fk("agent_links", "connection_id", "oauth_consents"),
        _fk("agent_links", "asset_id", "assets"),
        _pk("agent_links"),
        _unique("agent_links", "token_hash"),
    )
    _index("agent_links", "connection_id", "asset_id", "expires_at")


def downgrade() -> None:
    for table in (
        "agent_links",
        "oauth_client_assertions",
        "oauth_consents",
        "oauth_access_tokens",
        "oauth_refresh_tokens",
        "oauth_client_resources",
        "oauth_resources",
        "oauth_clients",
        "jwks",
    ):
        op.drop_table(table)
