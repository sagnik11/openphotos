"""Revision 0007 (Better Auth): data conversion and the last-owner trigger. Needs Postgres."""

import uuid
from collections.abc import Iterator

import pytest
import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from sqlalchemy.exc import IntegrityError

from openphotos.db.models import Base
from openphotos.ids import uuid7

HASH = (
    "$argon2id$v=19$m=19456,t=2,p=1$zSi7UsBPtJKBLfmABQamTA"
    "$S8fXiA2noduiPM95OBbS1EwPQXFiCRjRMAspYpQOvmc"
)


@pytest.fixture
def engine(database_url: str) -> Iterator[sa.Engine]:
    eng = sa.create_engine(database_url)
    yield eng
    eng.dispose()


def _empty_at(alembic_config: Config, engine: sa.Engine, revision: str) -> None:
    command.upgrade(alembic_config, "head")
    with engine.begin() as conn:
        names = ", ".join(t.name for t in Base.metadata.sorted_tables)
        conn.execute(sa.text(f"TRUNCATE {names} CASCADE"))
    command.downgrade(alembic_config, revision)


def test_upgrade_converts_users(alembic_config: Config, engine: sa.Engine) -> None:
    _empty_at(alembic_config, engine, "0006")
    owner, disabled, invited = uuid7(), uuid7(), uuid7()
    with engine.begin() as conn:
        conn.execute(
            sa.text(
                "INSERT INTO users (id, email, display_name, role, password_hash, disabled_at) "
                "VALUES (:o, 'Owner@Example.TEST', 'Owner', 'owner', :h, NULL), "
                "(:d, 'gone@example.test', 'Gone', 'member', :h, now()), "
                "(:i, 'new@example.test', 'New', 'member', NULL, NULL)"
            ),
            {"o": owner, "d": disabled, "i": invited, "h": HASH},
        )
    command.upgrade(alembic_config, "0007")
    with engine.connect() as conn:
        users = {
            row.id: row
            for row in conn.execute(sa.text("SELECT id, email, banned, ban_reason FROM users"))
        }
        accounts = conn.execute(
            sa.text("SELECT user_id, account_id, provider_id, password FROM accounts")
        ).all()
    assert users[owner].email == "owner@example.test"
    assert users[owner].banned is False
    assert users[disabled].banned is True
    assert users[invited].banned is False
    assert sorted((a.user_id, a.account_id, a.provider_id, a.password) for a in accounts) == sorted(
        [
            (owner, str(owner), "credential", HASH),
            (disabled, str(disabled), "credential", HASH),
        ]
    )

    # And back: passwords and the disabled flag return to the users table.
    command.downgrade(alembic_config, "0006")
    with engine.connect() as conn:
        rows = {
            row.id: row
            for row in conn.execute(sa.text("SELECT id, password_hash, disabled_at FROM users"))
        }
    assert rows[owner].password_hash == HASH
    assert rows[owner].disabled_at is None
    assert rows[disabled].disabled_at is not None
    assert rows[invited].password_hash is None
    command.upgrade(alembic_config, "head")


def _add_user(conn: sa.Connection, role: str, *, banned: bool = False) -> uuid.UUID:
    user_id = uuid7()
    conn.execute(
        sa.text(
            "INSERT INTO users (id, email, display_name, role, banned) "
            "VALUES (:id, :email, 'U', :role, :banned)"
        ),
        {"id": user_id, "email": f"{user_id.hex}@example.test", "role": role, "banned": banned},
    )
    return user_id


def test_last_active_owner_cannot_be_removed(alembic_config: Config, engine: sa.Engine) -> None:
    _empty_at(alembic_config, engine, "head")
    with engine.begin() as conn:
        owner = _add_user(conn, "owner")
        member = _add_user(conn, "member")
        _add_user(conn, "owner", banned=True)  # a disabled owner does not count

    for statement in (
        "UPDATE users SET role = 'admin' WHERE id = :id",
        "UPDATE users SET banned = true WHERE id = :id",
        "DELETE FROM users WHERE id = :id",
    ):
        with pytest.raises(IntegrityError, match="active owner"), engine.begin() as conn:
            conn.execute(sa.text(statement), {"id": owner})

    with engine.begin() as conn:
        # Unrelated changes to the owner and changes to others are fine.
        conn.execute(
            sa.text("UPDATE users SET display_name = 'Renamed' WHERE id = :id"), {"id": owner}
        )
        conn.execute(sa.text("UPDATE users SET banned = true WHERE id = :id"), {"id": member})
        # With a second active owner, the first can step down.
        conn.execute(sa.text("UPDATE users SET role = 'owner' WHERE id = :id"), {"id": member})
    with engine.begin() as conn:
        conn.execute(sa.text("UPDATE users SET banned = false WHERE id = :id"), {"id": member})
        conn.execute(sa.text("UPDATE users SET role = 'member' WHERE id = :id"), {"id": owner})
