"""Better Auth: account tables for the Node auth service (docs/product-plan/11 Q19b).

Revision ID: 0008
Revises: 0007
Create Date: 2026-12-21

Alembic stays the only owner of the schema; Better Auth never migrates (it only checks at
startup that the tables and columns it uses exist). The field mapping is auth/src/schema.ts.

* ``users`` becomes Better Auth's ``user`` model: adds ``email_verified``, ``image``,
  ``updated_at`` and the admin plugin's ``banned``, ``ban_reason``, ``ban_expires``. Disabled
  users (``disabled_at``) become banned. Emails are lowercased (Better Auth looks them up in
  lowercase) and a CHECK keeps them so. ``password_hash`` moves to ``accounts.password`` as a
  ``credential`` account: the argon2id hashes are kept as they are and still verify.
* ``sessions`` is replaced by Better Auth's session table. Existing sessions cannot be
  converted (only token hashes were stored), so everyone signs in again after the upgrade.
* New ``accounts``, ``verifications``, ``rate_limits`` and ``passkeys`` (OP-012) tables.
* ``auth_throttle`` is dropped: Better Auth's rate limiter (``rate_limits``) replaces it.
* A trigger on ``users`` refuses any update or delete that would leave no active (not banned)
  owner. It serializes those changes with an advisory lock, so two owners demoting or disabling
  each other at the same moment cannot both succeed.

Downgrade restores the OP-011 schema: passwords go back to ``users.password_hash``, banned users
get ``disabled_at``, and all sessions, rate-limit counters and passkeys are dropped.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import context, op
from sqlalchemy.dialects import postgresql

from openphotos.ids import uuid7

revision: str = "0008"
down_revision: str | None = "0007"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

UUID = postgresql.UUID(as_uuid=True)
NOW = sa.text("now()")
# The advisory lock id 8029968092369937778 is 0x6F702D6F776E6572 ("op-owner").

KEEP_AN_OWNER_FUNCTION = """
CREATE FUNCTION users_keep_an_owner() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF OLD.role = 'owner' AND NOT OLD.banned
       AND (TG_OP = 'DELETE' OR NEW.role <> 'owner' OR NEW.banned) THEN
        PERFORM pg_advisory_xact_lock(8029968092369937778);
        IF NOT EXISTS (
            SELECT 1 FROM users WHERE role = 'owner' AND NOT banned AND id <> OLD.id
        ) THEN
            RAISE EXCEPTION 'at least one active owner must remain'
                USING ERRCODE = 'check_violation', CONSTRAINT = 'users_keep_an_owner';
        END IF;
    END IF;
    IF TG_OP = 'DELETE' THEN
        RETURN OLD;
    END IF;
    RETURN NEW;
END
$$
"""


def _ts(name: str, *, nullable: bool = True, default_now: bool = False) -> sa.Column:
    return sa.Column(
        name,
        sa.DateTime(timezone=True),
        nullable=nullable,
        server_default=NOW if default_now else None,
    )


def _user_fk(table: str) -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint(
        ["user_id"], ["users.id"], name=op.f(f"fk_{table}_user_id_users"), ondelete="CASCADE"
    )


def upgrade() -> None:
    # --- users -------------------------------------------------------------------------------
    op.add_column(
        "users",
        sa.Column("email_verified", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.add_column("users", sa.Column("image", sa.Text(), nullable=True))
    op.add_column("users", _ts("updated_at", nullable=False, default_now=True))
    op.add_column(
        "users", sa.Column("banned", sa.Boolean(), nullable=False, server_default=sa.false())
    )
    op.add_column("users", sa.Column("ban_reason", sa.Text(), nullable=True))
    op.add_column("users", _ts("ban_expires"))
    op.alter_column("users", "role", server_default="member")
    op.execute(
        "UPDATE users SET banned = true, ban_reason = 'Disabled' WHERE disabled_at IS NOT NULL"
    )
    op.execute("UPDATE users SET email = lower(email) WHERE email <> lower(email)")
    op.create_check_constraint(op.f("ck_users_email_lowercase"), "users", "email = lower(email)")

    # --- accounts (passwords move here) ------------------------------------------------------
    op.create_table(
        "accounts",
        sa.Column("id", UUID, nullable=False),
        sa.Column("account_id", sa.Text(), nullable=False),
        sa.Column("provider_id", sa.Text(), nullable=False),
        sa.Column("user_id", UUID, nullable=False),
        sa.Column("access_token", sa.Text(), nullable=True),
        sa.Column("refresh_token", sa.Text(), nullable=True),
        sa.Column("id_token", sa.Text(), nullable=True),
        _ts("access_token_expires_at"),
        _ts("refresh_token_expires_at"),
        sa.Column("scope", sa.Text(), nullable=True),
        sa.Column("password", sa.Text(), nullable=True),
        _ts("created_at", nullable=False, default_now=True),
        _ts("updated_at", nullable=False, default_now=True),
        _user_fk("accounts"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_accounts")),
        sa.UniqueConstraint(
            "provider_id", "account_id", name=op.f("uq_accounts_provider_id_account_id")
        ),
    )
    op.create_index(op.f("ix_accounts_user_id"), "accounts", ["user_id"])

    if context.is_offline_mode():
        # Rendered SQL cannot call the Python UUIDv7 generator; these rows get version-4 ids.
        op.execute(
            "INSERT INTO accounts (id, account_id, provider_id, user_id, password) "
            "SELECT gen_random_uuid(), id::text, 'credential', id, password_hash "
            "FROM users WHERE password_hash IS NOT NULL"
        )
    else:
        bind = op.get_bind()
        rows = bind.execute(
            sa.text("SELECT id, password_hash FROM users WHERE password_hash IS NOT NULL")
        ).all()
        for user_id, password_hash in rows:
            bind.execute(
                sa.text(
                    "INSERT INTO accounts (id, account_id, provider_id, user_id, password) "
                    "VALUES (:id, :account_id, 'credential', :user_id, :password)"
                ),
                {
                    "id": uuid7(),
                    "account_id": str(user_id),
                    "user_id": user_id,
                    "password": password_hash,
                },
            )
    op.drop_column("users", "password_hash")
    op.drop_column("users", "disabled_at")

    # --- sessions (replaced) -----------------------------------------------------------------
    op.drop_table("sessions")
    op.create_table(
        "sessions",
        sa.Column("id", UUID, nullable=False),
        sa.Column("user_id", UUID, nullable=False),
        sa.Column("token", sa.Text(), nullable=False),
        _ts("expires_at", nullable=False),
        _ts("created_at", nullable=False, default_now=True),
        _ts("updated_at", nullable=False, default_now=True),
        sa.Column("ip_address", sa.Text(), nullable=True),
        sa.Column("user_agent", sa.Text(), nullable=True),
        sa.Column("impersonated_by", UUID, nullable=True),
        _user_fk("sessions"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_sessions")),
        sa.UniqueConstraint("token", name=op.f("uq_sessions_token")),
    )
    op.create_index(op.f("ix_sessions_user_id"), "sessions", ["user_id"])

    # --- verifications, rate_limits, passkeys ------------------------------------------------
    op.create_table(
        "verifications",
        sa.Column("id", UUID, nullable=False),
        sa.Column("identifier", sa.Text(), nullable=False),
        sa.Column("value", sa.Text(), nullable=False),
        _ts("expires_at", nullable=False),
        _ts("created_at", nullable=False, default_now=True),
        _ts("updated_at", nullable=False, default_now=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_verifications")),
    )
    op.create_index(op.f("ix_verifications_identifier"), "verifications", ["identifier"])

    op.create_table(
        "rate_limits",
        sa.Column("id", UUID, nullable=False),
        sa.Column("key", sa.Text(), nullable=False),
        sa.Column("count", sa.Integer(), nullable=False),
        sa.Column("last_request", sa.BigInteger(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_rate_limits")),
        sa.UniqueConstraint("key", name=op.f("uq_rate_limits_key")),
    )

    op.create_table(
        "passkeys",
        sa.Column("id", UUID, nullable=False),
        sa.Column("name", sa.Text(), nullable=True),
        sa.Column("public_key", sa.Text(), nullable=False),
        sa.Column("user_id", UUID, nullable=False),
        sa.Column("credential_id", sa.Text(), nullable=False),
        sa.Column("counter", sa.BigInteger(), nullable=False),
        sa.Column("device_type", sa.Text(), nullable=False),
        sa.Column("backed_up", sa.Boolean(), nullable=False),
        sa.Column("transports", sa.Text(), nullable=True),
        _ts("created_at", nullable=False, default_now=True),
        sa.Column("aaguid", sa.Text(), nullable=True),
        _user_fk("passkeys"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_passkeys")),
        sa.UniqueConstraint("credential_id", name=op.f("uq_passkeys_credential_id")),
    )
    op.create_index(op.f("ix_passkeys_user_id"), "passkeys", ["user_id"])

    # --- auth_throttle (replaced by rate_limits) ---------------------------------------------
    op.drop_table("auth_throttle")

    # --- at least one active owner -----------------------------------------------------------
    op.execute(KEEP_AN_OWNER_FUNCTION)
    op.execute(
        "CREATE TRIGGER users_keep_an_owner BEFORE UPDATE OR DELETE ON users "
        "FOR EACH ROW EXECUTE FUNCTION users_keep_an_owner()"
    )


def downgrade() -> None:
    op.execute("DROP TRIGGER users_keep_an_owner ON users")
    op.execute("DROP FUNCTION users_keep_an_owner()")

    op.create_table(
        "auth_throttle",
        sa.Column("key", sa.Text(), nullable=False),
        sa.Column("failures", sa.Integer(), nullable=False),
        _ts("last_failure_at", nullable=False),
        _ts("locked_until"),
        sa.PrimaryKeyConstraint("key", name=op.f("pk_auth_throttle")),
    )
    op.create_index(op.f("ix_auth_throttle_last_failure_at"), "auth_throttle", ["last_failure_at"])

    op.drop_table("passkeys")
    op.drop_table("rate_limits")
    op.drop_table("verifications")

    op.drop_table("sessions")
    op.create_table(
        "sessions",
        sa.Column("id", UUID, nullable=False),
        sa.Column("user_id", UUID, nullable=False),
        sa.Column("token_hash", sa.LargeBinary(), nullable=False),
        sa.Column("device", sa.Text(), nullable=True),
        _ts("created_at", nullable=False, default_now=True),
        _ts("last_used_at", nullable=False, default_now=True),
        _ts("expires_at", nullable=False),
        _ts("revoked_at"),
        _user_fk("sessions"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_sessions")),
        sa.UniqueConstraint("token_hash", name=op.f("uq_sessions_token_hash")),
    )
    op.create_index(op.f("ix_sessions_user_id"), "sessions", ["user_id"])

    op.add_column("users", sa.Column("password_hash", sa.Text(), nullable=True))
    op.add_column("users", _ts("disabled_at"))
    op.execute(
        "UPDATE users SET password_hash = a.password FROM accounts a "
        "WHERE a.user_id = users.id AND a.provider_id = 'credential'"
    )
    op.execute("UPDATE users SET disabled_at = now() WHERE banned")
    op.drop_table("accounts")

    op.drop_constraint(op.f("ck_users_email_lowercase"), "users", type_="check")
    op.alter_column("users", "role", server_default=None)
    for column in ("ban_expires", "ban_reason", "banned", "updated_at", "image", "email_verified"):
        op.drop_column("users", column)
