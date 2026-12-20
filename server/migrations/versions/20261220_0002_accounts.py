"""Accounts (OP-011): admin role, password-reset links, sign-in throttling.

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-20

- ``users.role`` and ``invites.role`` accept ``admin``.
- ``invites`` gains ``purpose`` (``invite`` or ``reset``) and ``user_id`` (the account a reset
  link is for).
- New ``auth_throttle`` table: failure counters and lockouts per account and per address.

Downgrade turns admins into members and deletes reset links, because schema v1 cannot hold them.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

UUID = postgresql.UUID(as_uuid=True)


def upgrade() -> None:
    for table in ("users", "invites"):
        op.drop_constraint(op.f(f"ck_{table}_role"), table, type_="check")
        op.create_check_constraint(
            op.f(f"ck_{table}_role"), table, "role IN ('owner', 'admin', 'member')"
        )

    op.add_column(
        "invites",
        sa.Column("purpose", sa.Text(), nullable=False, server_default="invite"),
    )
    op.add_column("invites", sa.Column("user_id", UUID, nullable=True))
    op.create_foreign_key(
        op.f("fk_invites_user_id_users"),
        "invites",
        "users",
        ["user_id"],
        ["id"],
        ondelete="CASCADE",
    )
    op.create_index(op.f("ix_invites_user_id"), "invites", ["user_id"])
    op.create_check_constraint(
        op.f("ck_invites_purpose"), "invites", "purpose IN ('invite', 'reset')"
    )
    op.create_check_constraint(
        op.f("ck_invites_reset_target"),
        "invites",
        "(purpose = 'reset') = (user_id IS NOT NULL)",
    )

    op.create_table(
        "auth_throttle",
        sa.Column("key", sa.Text(), nullable=False),
        sa.Column("failures", sa.Integer(), nullable=False),
        sa.Column("last_failure_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("locked_until", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("key", name=op.f("pk_auth_throttle")),
    )
    op.create_index(op.f("ix_auth_throttle_last_failure_at"), "auth_throttle", ["last_failure_at"])


def downgrade() -> None:
    op.drop_table("auth_throttle")

    op.execute("DELETE FROM invites WHERE purpose = 'reset'")
    op.drop_constraint(op.f("ck_invites_reset_target"), "invites", type_="check")
    op.drop_constraint(op.f("ck_invites_purpose"), "invites", type_="check")
    op.drop_index(op.f("ix_invites_user_id"), table_name="invites")
    op.drop_constraint(op.f("fk_invites_user_id_users"), "invites", type_="foreignkey")
    op.drop_column("invites", "user_id")
    op.drop_column("invites", "purpose")

    for table in ("users", "invites"):
        op.execute(f"UPDATE {table} SET role = 'member' WHERE role = 'admin'")  # noqa: S608
        op.drop_constraint(op.f(f"ck_{table}_role"), table, type_="check")
        op.create_check_constraint(op.f(f"ck_{table}_role"), table, "role IN ('owner', 'member')")
