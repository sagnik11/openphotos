"""Harnesses for the key-lifecycle tests: a repository plus ways to seed non-key rows."""

import uuid

from keykit import Harness
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from openphotos.db.models import AuditLog, Library, StorageConfig, User
from openphotos.ids import uuid7
from openphotos.keys.repo import MemoryKeyRepository
from openphotos.keys.sql import SqlKeyRepository


class MemoryHarness(Harness):
    def __init__(self) -> None:
        self.memory = MemoryKeyRepository()
        self.repo = self.memory

    async def add_library(self) -> uuid.UUID:
        library_id = uuid7()
        self.memory.add_library(library_id)
        return library_id

    async def add_credentials(self, blob: bytes | None) -> uuid.UUID:
        config_id = uuid7()
        self.memory.add_credentials(config_id, blob)
        return config_id

    async def audit_actions(self) -> list[str]:
        return [entry[0] for entry in self.memory.committed.audit]


class SqlHarness(Harness):
    def __init__(self, session: AsyncSession) -> None:
        self.session = session
        self.repo = SqlKeyRepository(session)

    async def add_library(self) -> uuid.UUID:
        user = User(
            id=uuid7(),
            email=f"{uuid.uuid4().hex}@example.test",
            display_name="T",
            role="member",
        )
        self.session.add(user)
        await self.session.flush()
        library = Library(id=uuid7(), owner_id=user.id, name="L")
        self.session.add(library)
        await self.session.commit()
        return library.id

    async def add_credentials(self, blob: bytes | None) -> uuid.UUID:
        row = StorageConfig(id=uuid7(), provider="s3", bucket="b", credentials_enc=blob)
        self.session.add(row)
        await self.session.commit()
        return row.id

    async def audit_actions(self) -> list[str]:
        rows = await self.session.scalars(select(AuditLog.action).order_by(AuditLog.at))
        await self.session.rollback()
        return list(rows)
