"""Helpers for the session tests: write users and sessions the way the auth service does."""

import secrets
import string
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import sqlalchemy as sa

from openphotos.auth.session import SECURE_COOKIE_NAME, sign
from openphotos.ids import uuid7

SECRET = "test-better-auth-secret-0123456789abcdef"
_ALPHABET = string.ascii_letters + string.digits


@dataclass
class Seeder:
    """Writes users and sessions as the auth service (Better Auth) does. Libraries are this
    server's (``openphotos.auth.library``); ``library=True`` pre-creates one without a key."""

    engine: sa.Engine

    def user(
        self,
        role: str = "owner",
        *,
        banned: bool = False,
        ban_expires: datetime | None = None,
        library: bool = False,
    ) -> uuid.UUID:
        user_id = uuid7()
        with self.engine.begin() as conn:
            conn.execute(
                sa.text(
                    "INSERT INTO users (id, email, display_name, role, banned, ban_expires) "
                    "VALUES (:id, :email, :name, :role, :banned, :ban_expires)"
                ),
                {
                    "id": user_id,
                    "email": f"{user_id.hex}@example.test",
                    "name": "Test",
                    "role": role,
                    "banned": banned,
                    "ban_expires": ban_expires,
                },
            )
            if not library:
                return user_id
            conn.execute(
                sa.text(
                    "INSERT INTO libraries (id, owner_id, name, key_version) "
                    "VALUES (:id, :owner, 'Library', 1)"
                ),
                {"id": uuid7(), "owner": user_id},
            )
        return user_id

    def session(
        self,
        user_id: uuid.UUID,
        *,
        age: timedelta = timedelta(minutes=1),
        expires_in: timedelta = timedelta(days=30),
        impersonated_by: uuid.UUID | None = None,
    ) -> str:
        """Insert a session; returns the signed cookie value."""
        token = "".join(secrets.choice(_ALPHABET) for _ in range(32))
        now = datetime.now(UTC)
        with self.engine.begin() as conn:
            conn.execute(
                sa.text(
                    "INSERT INTO sessions (id, user_id, token, expires_at, created_at, "
                    "updated_at, impersonated_by) VALUES (:id, :user_id, :token, :expires_at, "
                    ":created_at, :created_at, :impersonated_by)"
                ),
                {
                    "id": uuid7(),
                    "user_id": user_id,
                    "token": token,
                    "expires_at": now + expires_in,
                    "created_at": now - age,
                    "impersonated_by": impersonated_by,
                },
            )
        return sign(token, SECRET)

    def execute(self, sql: str, **params: object) -> None:
        with self.engine.begin() as conn:
            conn.execute(sa.text(sql), params)


def cookie(value: str) -> dict[str, str]:
    return {"Cookie": f"{SECURE_COOKIE_NAME}={value}"}
