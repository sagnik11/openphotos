"""Shared library: who sees the photos of the whole server, and who only albums.

Revision ID: 0034
Revises: 0033
Create Date: 2027-01-14

``users.library_access`` and ``invites.library_access`` are ``all`` (invited to the server) or
``albums`` (invited by sharing an album). The database default is ``albums``: whatever does not know
the column, such as the previous auth service while the new one starts, makes accounts that see
only the albums shared with them. The previous code works on with the columns there.

Nobody sees more by this migration alone: the columns mean nothing until the owner switches the
shared library on (``openphotos.sharing.library``). Existing members get ``albums``, because it is
not certain how they joined; the owner is asked about each of them. An unused invite is ``all`` only
if the audit log says that it was made as an invite to the server and no album share points to it.

``op_sharing_notify`` tells the API processes (channel ``openphotos_sharing``, without content) when
the switches, somebody's access or role, or the set of libraries changed, whoever changed it.

A constant default means that no row is rewritten; both tables have a row per person or link.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0034"
down_revision: str | None = "0033"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

NOTIFY_FUNCTION = """
CREATE FUNCTION op_sharing_notify() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    PERFORM pg_notify('openphotos_sharing', '');
    RETURN NULL;
END
$$
"""

# (trigger, table, events and condition)
TRIGGERS = (
    (
        "op_sharing_users",
        "users",
        "AFTER UPDATE ON users FOR EACH ROW WHEN ("
        "(OLD.role, OLD.library_access) IS DISTINCT FROM (NEW.role, NEW.library_access))",
    ),
    ("op_sharing_libraries", "libraries", "AFTER INSERT OR DELETE ON libraries FOR EACH STATEMENT"),
    (
        "op_sharing_settings_write",
        "settings",
        "AFTER INSERT OR UPDATE ON settings FOR EACH ROW "
        "WHEN (NEW.key IN ('library.shared', 'library.shared_locations'))",
    ),
    (
        "op_sharing_settings_delete",
        "settings",
        "AFTER DELETE ON settings FOR EACH ROW "
        "WHEN (OLD.key IN ('library.shared', 'library.shared_locations'))",
    ),
)


def upgrade() -> None:
    for table in ("users", "invites"):
        op.add_column(
            table,
            sa.Column(
                "library_access", sa.Text(), server_default=sa.text("'albums'"), nullable=False
            ),
        )
        op.create_check_constraint(
            op.f(f"ck_{table}_library_access"), table, "library_access IN ('all', 'albums')"
        )
    op.execute("UPDATE users SET library_access = 'all' WHERE role IN ('owner', 'admin')")
    op.execute(
        """
UPDATE invites i SET library_access = 'all'
WHERE i.purpose = 'invite' AND i.used_at IS NULL
  AND NOT EXISTS (SELECT 1 FROM album_shares s WHERE s.invite_id = i.id)
  AND EXISTS (SELECT 1 FROM audit_log a WHERE a.action = 'invite.create'
              AND a.target = i.id::text AND a.detail ->> 'via' IS NULL)
"""
    )
    op.execute(NOTIFY_FUNCTION)
    for name, _table, when in TRIGGERS:
        op.execute(f"CREATE TRIGGER {name} {when} EXECUTE FUNCTION op_sharing_notify()")


def downgrade() -> None:
    for name, table, _when in TRIGGERS:
        op.execute(f"DROP TRIGGER {name} ON {table}")
    op.execute("DROP FUNCTION op_sharing_notify()")
    for table in ("invites", "users"):
        op.drop_constraint(op.f(f"ck_{table}_library_access"), table, type_="check")
        op.drop_column(table, "library_access")
